import asyncio
import json
import logging
import os
import re
import sqlite3
import sys
import time
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field, PositiveFloat
from starlette.middleware.trustedhost import TrustedHostMiddleware

import adapter
import daybook
import dual as comparison
import inspection
import nas_link
import research
import sources
import strategy
import universe
from config import CONFIG
from execution import phase
from feeds import (
    ARCHIVE,
    BASE,
    CLOSE,
    CN,
    DEFAULT,
    DT,
    SECTOR,
    active,
    amount,
    bar_source,
    batch,
    calendar,
    daily,
    fetch,
    market,
    minutes,
    replay,
    routes,
    sector,
    tz,
)
from operations import Store
from plan import BF, BOOK, CORE, CY, KC, SH, SZ, YK, BaseModel, Plan, evaluate, mins
from updater import ROOT, channel

(ROOT / "local").mkdir(exist_ok=True)
db = sqlite3.connect(os.environ.get("DESK_DB", ROOT / "local/desk.db"))
db.executescript("""
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS minutes(day TEXT,t INTEGER,payload TEXT NOT NULL,PRIMARY KEY(day,t));
CREATE TABLE IF NOT EXISTS alerts(id INTEGER PRIMARY KEY,day TEXT,k TEXT,stamp TEXT,msg TEXT, UNIQUE(day,k));
CREATE TABLE IF NOT EXISTS fills(id INTEGER PRIMARY KEY, nonce TEXT UNIQUE, stamp TEXT,code TEXT, qty INTEGER, px REAL, source TEXT);
""")


def get(k, default=None):
    row = db.execute("select v from settings where k=?", (k,)).fetchone()
    return json.loads(row[0]) if row else default


def put(k, v):
    with db:
        db.execute(
            "insert or replace into settings values(?,?)",
            (k, json.dumps(v, ensure_ascii=False)),
        )


def commit_scan(results, events):
    """Commit the observed watermarks, plan phases and alert outbox together."""
    with db:
        db.execute(
            "insert or replace into settings values('market82',?)",
            (json.dumps(results, ensure_ascii=False),),
        )
        db.executemany(
            "insert or ignore into alerts(day,k,stamp,msg) values(?,?,?,?)", events
        )


def plan():
    return Plan.model_validate(get("plan", {}))


def codes():
    return list(
        dict.fromkeys(
            DEFAULT + get("extra", []) + (desk.keys() if "desk" in globals() else [])
        )
    )


def now():
    return datetime.now(CN)


def hhmm(t):
    return t.hour * 100 + t.minute


def recent(r, dt):
    return (
        r
        and not r.get("conflict")
        and not r.get("closeOnly")
        and -2
        <= (dt - datetime.fromisoformat(r["stamp"])).total_seconds()
        <= CONFIG["alerts"]["fresh"]
        and (r["volume"] or 0) > 0
    )


def log(day, key, msg, dt):
    with db:
        db.execute(
            "insert or ignore into alerts(day,k,stamp,msg) values(?,?,?,?)",
            (day, key, dt.strftime("%m-%d %H:%M:%S"), msg),
        )


def fail(msg):
    raise HTTPException(400, msg)


providers = sources.Sources(get("health"))
snapshot = get("snapshot", {})
bars = inspection.clean(get("bars", {}), now())
saved_rows = get("last-good", {})
for key, quote in snapshot.get("rows", {}).items():
    if not quote.get("conflict"):
        saved_rows.setdefault(key, quote)
# Never arm a trigger using a snapshot from a different process.
snapshot.update(offline=True, q={}, rows={})
scan = {
    "phase": "等待首轮报价",
    "done": 0,
    "total": 0,
    "running": False,
    "revision": 0,
    "result": get("last-study"),
    "model": "本机规则",
}
wake = asyncio.Event()
first_poll = asyncio.Event()
reconnect = asyncio.Event()
backwards = set()
history_due = {}

flows = get("flows", {})
for key, v in CLOSE["flows"].items():
    flows.setdefault(key, [CLOSE["date"] + "T15:00:00+08:00", round(v / 1e8, 3)])
lock = asyncio.Lock()


def needs_history(code):
    # The old endpoint returned either 90 or 91 rows. Remember successful
    # 300-bar requests even for newly listed stocks with limited history.
    return not bars.get(code) or (
        len(bars[code]) < 100 and get("expanded-" + code) != bars[code][-1][0]
    )


def final_quote(m, stamp, dt):
    """Use the exchange session, including early closes and HK closing auctions."""
    try:
        close = universe.close_time(m, stamp[:10])
        ready = close + timedelta(minutes=10) if m == "HK" else close
        return (
            dt >= ready
            and datetime.fromisoformat(stamp) <= dt
            and universe.closing_quote(m, stamp, close)
        )
    except (ValueError, TypeError, IndexError):
        return False


async def enrich(client, targets=None):
    sem = asyncio.Semaphore(4)

    async def load(r):
        k = r["code"]
        async with sem:
            try:
                if (
                    targets is None
                    and bars.get(k)
                    and bars[k][-1][0] == r["stamp"][:10]
                    and not needs_history(k)
                    and get("closed-" + k) == r["stamp"][:10]
                ):
                    return
                data = await daily(client, r)
                if data:
                    # A delayed fallback must not replace a newer daily series.
                    previous = bars.get(k)
                    if previous and (
                        data[-1][0] < previous[-1][0]
                        or (len(data) < 100 <= len(previous))
                        or (
                            data[-1][0] == previous[-1][0] and len(data) < len(previous)
                        )
                    ):
                        return
                    bars[k] = data
                    if len(data) < 100:
                        put("expanded-" + k, data[-1][0])
                    if data[-1][0] == r["stamp"][:10] and final_quote(
                        market(k), r["stamp"], now()
                    ):
                        put("closed-" + k, r["stamp"][:10])
            except Exception:
                logging.getLogger(__name__).exception("factor %s", k)

            finally:
                if targets is not None:
                    scan["done"] += 1
                    scan["revision"] += 1
                    if scan["done"] % 8 == 0:
                        put("bars", bars)

    todo = targets if targets is not None else list(snapshot.get("rows", {}).values())
    try:
        await asyncio.gather(*(load(r) for r in todo))
    finally:
        put("bars", bars)


def rows():
    out = {}
    for k, r in snapshot.get("rows", {}).items():
        rec = r.copy()
        stamp = r["stamp"][:10]
        d = bars.get(k, [])
        if (
            d
            and not inspection.stale_bars(d, stamp, market(k))
            and d[-1][0] <= stamp
            and (datetime.fromisoformat(stamp) - datetime.fromisoformat(d[-1][0])).days
            <= 7
        ):
            try:
                rec["source"] = bar_source(d)
                rec.update(strategy.features(d, stamp, r["px"]))
            except (ValueError, TypeError, IndexError):
                pass
        if k in flows:
            ts, flow = flows[k]
            age = (
                datetime.fromisoformat(r["stamp"]) - datetime.fromisoformat(ts)
            ).total_seconds()
            if ts[:10] == stamp and (
                abs(age) <= 180
                or (ts[11:16] >= "15:00" and r["stamp"][11:16] >= "15:00")
            ):
                rec.update(flowDay=ts, flow=flow)
        out[k] = rec
    return out


def live_plan(p, t, q, h, first, *, record=False):
    key = [p.day.isoformat(), p.line]
    saved = get("branch", {})
    locked = saved["result"] if saved.get("key") == key else None
    result = evaluate(p, t, q, h, first, locked)
    if record and not locked and result["at"]:
        put("branch", {"key": key, "result": [result["branch"], result["at"]]})
    return result


store = Store(db)
desk = daybook.Desk(sys.modules[__name__])
scanner = universe.Scanner(sys.modules[__name__])
dual = comparison.Engine(sys.modules[__name__])
aux = {}
status = {}
report_lock = asyncio.Lock()


def session_day(dt):
    cal = calendar("CN")
    today = dt.date().isoformat()
    session = cal.date_to_session(today, direction="next")
    if str(session.date()) == today and hhmm(dt) >= 1800:
        session = cal.next_session(session)
    prev = cal.previous_session(session)
    return str(session.date()), [
        str(cal.previous_session(prev).date()),
        str(prev.date()),
    ]


def logrows(limit=100, *, include_day=False):
    day = ",a.day" if include_day else ""
    return db.execute(
        f"""select a.id,a.stamp,a.msg,e.level,e.id{day} from alerts a left join evidence e on a.k='v2-'||e.id order by a.id desc limit ?""",
        (limit,),
    ).fetchall()


def register(p, source, dt, record_id):
    val = p.model_dump(mode="json")
    i = store.add(
        "plan", val["day"], dt, {"plan": val, "source": source, "report": record_id}
    )
    put("plan", val)
    put("planVersion", i)
    put("planSource", source)
    return i


async def historical_flows(c, day):
    key = "history-flow-" + day
    values = get(key, {})
    keys = [k for k in codes() if daybook.pulse.code(k)]
    if day == daybook.pulse.dates(now())[1]:
        await desk.capital.fill(c, keys, day, now())
        values.update(
            {
                k: f["amount"]
                for k, f in desk.cashflows.items()
                if k in keys
                and f["day"] == day
                and f.get("source") != daybook.capital.PROXY
            }
        )
        put(key, values)
    return values


def report_session(dt):
    # After reconciliation, prepare a separate draft for the next session.
    if 1510 <= hhmm(dt) < 1800:
        return session_day(dt.replace(hour=18))
    return session_day(dt)


async def generate(c, force=False):
    if report_lock.locked():
        if force:
            fail("正在生成，请稍候")
        return
    async with report_lock:
        dt = now()
        target, days = report_session(dt)
        stage = (
            next(
                x
                for t, x in [
                    (815, "08:15"),
                    (805, "08:05"),
                    (630, "06:30"),
                    (0, "晚间"),
                ]
                if hhmm(dt) >= t
            )
            if dt.date().isoformat() == target
            else "晚间"
        )
        if 1510 <= hhmm(dt) < 1800 and target > dt.date().isoformat():
            stage = "收盘后"
        if not force and get("generated") == [target, stage]:
            return
        if dt.date().isoformat() == target and 915 <= hhmm(dt) < 1800:
            status["research"] = "盘中禁止用事后数据重做盘前计划"
            return
        if not all(
            bars.get(k) and days[-1] in [b[0] for b in bars[k]]
            for k in [SH, CY, KC, *BOOK]
        ):
            status["research"] = "等待前一交易日完整日线"
            return
        cache = get("daily_cache", {})
        if not cache and (ROOT / "local/context.json").exists():
            cache = json.loads((ROOT / "local/context.json").read_text())
        ctx, prior_flows = await asyncio.gather(
            adapter.context(c, days, cache), historical_flows(c, days[-1])
        )
        if cache.get("days") == days:
            for k, v in cache.get("prices", {}).items():
                if (
                    v
                    and v[-1][0] >= (days[-2] if k in CONFIG["maps"] else days[-1])
                    and not ctx["prices"].get(k)
                ):
                    ctx["prices"][k] = v
                    ctx.setdefault("cached", {})[k] = cache.get("cached", {}).get(
                        k, cache["stamp"]
                    )
        # Persist completed closes only. Never promote an open session to historical close.
        for k in CONFIG["maps"]:
            q = ctx["world"].get(k)
            if q and q["phase"] in ("常规", "盘中", "盘前"):
                ctx["prices"][k] = [
                    v for v in ctx["prices"].get(k, []) if v[0] < q["stamp"][:10]
                ]
        put("daily_cache", ctx)
        dt = now()
        if report_session(dt)[0] != target or (
            target == dt.date().isoformat() and 915 <= hhmm(dt) < 1800
        ):
            return
        # Only accept dated auxiliary records. No substitution across sessions.
        for m in ctx["mood"]:
            if m.get("day"):
                saved = get("close-" + m["day"], {})
                if saved.get("amount"):
                    m["amount"] = saved["amount"]
        ctx["calendar"] = get("calendar", [])
        maps = get("maps", CONFIG["maps"])
        # A local calendar file holds user-selected events. Never infer dates from rumours.
        calendar_file = ROOT / "local/calendar.json"
        if calendar_file.exists():
            try:
                items = json.loads(calendar_file.read_text())
                ctx["calendar"] = [
                    v
                    for v in items
                    if isinstance(v, list)
                    and len(v) == 4
                    and all(isinstance(x, str) for x in v)
                    and 0
                    <= (date.fromisoformat(v[0]) - date.fromisoformat(target)).days
                    < 7
                ]
            except (ValueError, TypeError):
                status["calendar"] = "日历格式错误"
        manual = plan().day.isoformat() == target and get("planSource") == "manual"
        research_rows = rows()
        for k, v in prior_flows.items():
            if k in research_rows:
                research_rows[k].update(
                    flowDay=days[-1] + "T15:00:00+08:00",
                    flow=v,
                    flowSource="东财资金日线 · 日期按收盘标记",
                )
        report = await asyncio.to_thread(
            research.build,
            target,
            dt.isoformat(),
            dict(bars),
            research_rows,
            ctx,
            maps,
            plan() if manual else None,
            store.read("review", days[-1]),
        )
        report["stage"] = (
            stage
            if dt.date().isoformat() != target or hhmm(dt) < 915
            else "盘后补档 · 非盘前版本"
        )
        report["config"] = {
            **CONFIG,
            "discipline": CONFIG["discipline"]
            + [
                [x["day"], x["event"], x["text"]]
                for x in [
                    store.read("discipline", i=row[0])
                    for row in store.list("discipline")
                ]
            ],
        }
        report["barSources"] = {k: bar_source(v) for k, v in bars.items() if v}
        if (
            get("planSource") == "manual"
            and plan().day.isoformat() == target
            and report["p"] != plan().model_dump(mode="json")
        ):
            return
        version = store.add("report", target, dt, report)
        # Freeze the live strategy before auction. Late reports are read-only.
        if not manual and (dt.date().isoformat() < target or hhmm(dt) < 915):
            register(Plan.model_validate(report["p"]), "auto", dt, version)
        put("generated", [target, stage])
        status["research"] = "已归档 " + target + " " + stage
        return version


async def aux_watch(client):
    while True:
        dt = now()
        day = dt.strftime("%Y%m%d")
        t = hhmm(dt)
        try:
            if 915 <= t <= 1510 and calendar("CN").is_session(dt.date().isoformat()):
                start = time.monotonic()
                bulk = providers.ready("bulk")

                async def tracked(key, job, ok, total=1):
                    initial = time.monotonic()
                    val = await job
                    providers.log(key, initial, ok(val), total)
                    return val

                raw = await asyncio.gather(
                    tracked(
                        "bulk",
                        batch(client, codes()),
                        len,
                        sum(market(k) == "CN" for k in codes()) - 3,
                    )
                    if bulk
                    else asyncio.sleep(0, result={}),
                    tracked(
                        "limits",
                        fetch(client, DT + day),
                        lambda r, day=day: int(
                            isinstance(r, dict)
                            and str(r.get("qdate")) == day
                            and isinstance(r.get("tc"), int)
                        ),
                    ),
                    *(fetch(client, BASE + "minute/query?code=" + k) for k in (SH, SZ)),
                    return_exceptions=True,
                )
                extra, down, a, b = [x if isinstance(x, dict) else {} for x in raw]
                providers.log(
                    "minute", start, int(bool(a.get(SH))) + int(bool(b.get(SZ))), 2
                )
                st = extra.pop("sector", None)
                if extra:
                    for k, (ts, v) in extra.items():
                        desk.capital.ingest(k, ts, v, daybook.capital.BULK, now())
                    desk.capital.save_live()
                values = {}
                if str(down.get("qdate")) == day and isinstance(down.get("tc"), int):
                    values["down"] = down["tc"]
                if st and -3 <= (dt - st[0]).total_seconds() <= 60:
                    values["sector"] = st[1]
                    values["sectorTime"] = st[0].isoformat()
                else:
                    initial = time.monotonic()
                    point = None
                    if providers.ready("board"):
                        point = sources.board(await fetch(client, sources.BOARD), now())
                        providers.log("board", initial, int(bool(point)))
                    if point:
                        values["sector"], values["sectorTime"] = point
                    sec = {}
                    if not point and providers.ready("trends"):
                        initial = time.monotonic()
                        sec = sector(await fetch(client, SECTOR), day)
                        providers.log("trends", initial, int(bool(sec)))
                    times = [x for x in sec if 0 <= mins(t) - mins(x) <= 1]
                    if times:
                        values["sector"] = sec[max(times)]
                        values["sectorTime"] = dt.replace(
                            hour=max(times) // 100,
                            minute=max(times) % 100,
                            second=0,
                            microsecond=0,
                        ).isoformat()
                m = minutes(a.get(SH, {}).get("data"), day)
                n = minutes(b.get(SZ, {}).get("data"), day)
                if t >= 1130 and 1130 in m and 1130 in n:
                    values["noon"] = amount(m[1130][1], n[1130][1])
                aux.update(
                    day=day,
                    stamp=dt.timestamp(),
                    values=values,
                    history={i: v[0] for i, v in m.items() if i <= t},
                )
        except (
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            httpx.HTTPError,
            sqlite3.Error,
        ) as e:
            status["aux"] = type(e).__name__
        await asyncio.sleep(10 if 915 <= t <= 1510 else 30)


def monitor_gap(start, end):
    """Report missing poll coverage once, without manufacturing trade events."""
    limit = timedelta(seconds=CONFIG["alerts"]["fresh"])
    if end - start <= limit:
        return
    markets = []
    # Count only consecutive trading seconds. A pause spanning lunch or
    # the open can be long while its live portion is still within budget.
    for market, name in universe.MARKETS.items():
        t = max(start, end - timedelta(days=1))
        live_since = None
        while t < end:
            boundary = t.replace(second=0, microsecond=0) + timedelta(minutes=1)
            if active(market, t):
                live_since = live_since or t
            else:
                live_since = None
            if live_since and min(boundary, end) - live_since > limit:
                markets.append(name)
                break
            t = boundary
    if markets:
        log(
            end.date().isoformat(),
            f"monitor-gap-{int(start.timestamp())}",
            f"监测中断 · {'、'.join(markets)} · 北京时间 "
            f"{start:%m-%d %H:%M:%S} 至 {end:%m-%d %H:%M:%S} "
            "快照有缺口，可能漏掉买卖提醒，请核对计划和持仓",
            end,
        )


async def refresh(client):
    if lock.locked():
        return
    async with lock:
        keys = codes() + ["sh000300"]
        start = now()
        opened = {m: active(m, start) for m in ("CN", "US", "HK")}
        after = {
            p["code"]: datetime.fromisoformat(p.get("seen") or p["created"])
            for p in scanner.active_plans(start)
        }
        watchlist = list(dict.fromkeys([*keys, *after]))
        data = await providers.poll(
            client, watchlist, opened, get("preference", "auto"), after
        )
        dt = now()
        t = hhmm(dt)
        day = dt.strftime("%Y%m%d")
        iso = dt.date().isoformat()
        opened = {m: active(m, dt) for m in ("CN", "US", "HK")}
        # Never let a delayed feed overwrite a newer quote or re-arm a signal.
        # A second feed may publish the identical closing price with an earlier
        # timestamp. Retain the original timestamp in the cache; never upgrade age.
        confirmed = set()
        retained = {}
        backwards.clear()
        for k, v in data.items():
            prior = saved_rows.get(k)
            if not prior:
                continue
            lag = (
                datetime.fromisoformat(prior["stamp"])
                - datetime.fromisoformat(v["stamp"])
            ).total_seconds()
            if lag <= 0:
                continue
            if (
                not opened[v["market"]]
                and not v.get("conflict")
                and v["stamp"][:10] == prior["stamp"][:10]
                and final_quote(v["market"], v["stamp"], dt)
                and v["px"] == prior["px"]
                and v["prev"] == prior["prev"]
            ):
                confirmed.add(k)
                v["closeOnly"] = True
            elif (
                lag <= 3
                and opened[v["market"]]
                and not v.get("conflict")
                and not v.get("closeOnly")
                and recent(prior, dt)
            ):
                # Replicas can lag a few seconds. Keep the original time and
                # never submit the regressed or retained tick as a new signal.
                retained[k] = prior
            else:
                backwards.add(k)
        data = {
            k: v for k, v in data.items() if k not in backwards and k not in retained
        }
        if data:
            if last := status.get("lastQuotePoll"):
                monitor_gap(datetime.fromtimestamp(last, CN), dt)
            status["lastQuotePoll"] = dt.timestamp()
        scanner.observe(data, dt)
        data = {k: v for k, v in data.items() if k in keys}
        for k, v in data.items():
            if not v.get("conflict") and k not in confirmed:
                saved_rows[k] = v
        data.update((k, v) for k, v in retained.items() if k in keys)
        if not data:
            snapshot.update(offline=True, q={}, rows={})
            store.tracks.clear()
            desk.calculate(dt)
            return
        history = {}
        if snapshot.get("stamp", "")[:10] == iso:
            history = {int(k): v for k, v in snapshot["history"].items()}
        q = {
            k: r["px"]
            for k, r in data.items()
            if k in CORE
            and not r.get("conflict")
            and r["stamp"][:10] == iso
            and (not opened["CN"] or recent(r, dt))
        }
        if SH in q and SZ in q and data[SH]["amount"] and data[SZ]["amount"]:
            q["amount"] = round((data[SH]["amount"] + data[SZ]["amount"]) / 10000, 2)
        if aux.get("day") == day:
            if 0 <= dt.timestamp() - aux["stamp"] < 35 or (
                t >= 1500 and datetime.fromtimestamp(aux["stamp"], CN).hour >= 15
            ):
                q.update(aux["values"])
                if (
                    q.get("sectorTime")
                    and (dt - datetime.fromisoformat(q["sectorTime"])).total_seconds()
                    > 100
                ):
                    q.pop("sector", None)
            history.update(aux["history"])
        if SH in q and opened["CN"]:
            label = hhmm(datetime.fromisoformat(data[SH]["stamp"]))
            if 930 <= label <= t:
                history[label] = q[SH]
        if 915 <= t < 930 and SH in q and data[SH]["stamp"][11:16] >= "09:15":
            auction = get("auction", {})
            if auction.get("day") != day:
                auction = {"day": day}
            if t < 925:
                auction["sample"] = data[SH]
            elif "final" not in auction and data[SH]["stamp"][11:16] >= "09:25":
                auction["final"] = data[SH]
            put("auction", auction)
        snapshot.clear()
        snapshot.update(
            rows=data, stamp=dt.isoformat(), q=q, history=history, t=t, offline=False
        )
        if dt.timestamp() - status.get("lastWrite", 0) >= 30:
            put("snapshot", snapshot)
            put("last-good", saved_rows)
            put("health", {k: list(v) for k, v in providers.stats.items()})
            status["lastWrite"] = dt.timestamp()
        try:
            desk.calculate(dt)
        except Exception as error:
            desk.current["actions"] = []
            desk.error = "计划检查中断 · " + type(error).__name__
            logging.getLogger(__name__).exception("manual plan")
        p = plan()
        enabled = p.day == dt.date() and SH in q and (opened["CN"] or 1500 <= t <= 1505)
        s = live_plan(p, t, q, history, get("first") == day, record=enabled)
        if not enabled:
            s["events"] = {}
        if 1500 <= t and SH in q and data[SH]["stamp"][11:16] < "15:00":
            s["events"] = {}
        if (
            enabled
            and (930 <= t <= 1130 or 1300 <= t <= 1500)
            and (t != 1500 or data[SH]["stamp"][11:16] == "15:00")
        ):
            remember_minute(p, t, q, s)
        s = {**s, "events": {}, "branch": "手册", "windows": []}
        store.signals(
            dt,
            s,
            q,
            history,
            {
                k: r
                for k, r in data.items()
                if not r.get("conflict") and not r.get("closeOnly")
            },
            get("rules", {}),
            opened,
            get("planVersion"),
            (),
        )
        if (
            1505 <= t
            and SH in q
            and data[SH]["stamp"][11:16] >= "15:00"
            and not get("close-" + iso)
            and dt.timestamp() - status.get("reviewCheck", 0) > 60
        ):
            status["reviewCheck"] = dt.timestamp()
            review = store.review(
                iso, {k: r for k, r in data.items() if not r.get("conflict")}, s, dt
            )
            if not review["missing"]:
                put("close-" + iso, q)


def rushing(dt):
    return any(active(m, dt) for m in ("CN", "HK", "US")) or (
        (915 <= hhmm(dt) <= 930 or 1500 <= hhmm(dt) <= 1506)
        and calendar("CN").is_session(dt.date().isoformat())
    )


def idle(rush, elapsed, dt):
    pause = max(0.15, (2.4 if rush else 10) - elapsed)
    if rush:
        return pause
    # Recheck the session just after the next minute boundary.
    return min(pause, 60.02 - dt.second - dt.microsecond / 1_000_000)


async def watch(client):
    last = 0
    delay = 0
    failures = 0
    while True:
        started = asyncio.get_running_loop().time()
        dt = now()
        rush = rushing(dt)
        try:
            if (
                snapshot.get("offline")
                or len(snapshot.get("rows", {})) < len(codes()) + 1
            ) and failures == 0:
                delay = min(delay, 10)
            target = desk.current.get("day")
            if target and (
                target != daybook.pulse.dates(dt)[0]
                or desk.current.get("phase") != daybook.m.when(dt)
                and target == str(dt.date())
            ):
                delay = 0
            if rush or dt.timestamp() - last >= delay:
                await refresh(client)
                last = dt.timestamp()
                missing = set(codes()) - snapshot.get("rows", {}).keys()
                failures = min(5, failures + 1) if missing else 0
                delay = min(120, 10 * 2 ** (failures - 1)) if failures else 120
        except Exception as e:
            snapshot.update(offline=True, q={}, rows={})
            status["quotes"] = type(e).__name__
            logging.getLogger(__name__).exception("quote refresh")
        finally:
            first_poll.set()
        finished = now()
        busy = rushing(finished)
        pause = idle(busy, asyncio.get_running_loop().time() - started, finished)
        if busy and not rush:
            pause = 0.02
        try:
            await asyncio.wait_for(reconnect.wait(), pause)
            reconnect.clear()
            desk.capital.trigger.set()
            delay = 0
            failures = 0
        except TimeoutError:
            pass


def coverage(dt, old, opened):
    return inspection.coverage(
        codes(),
        {} if old else snapshot.get("rows", {}),
        saved_rows,
        bars,
        opened,
        dt,
        CONFIG["alerts"]["fresh"],
        backwards,
    )


def stock_keys():
    return [k for k in codes() if k not in CORE[:4]]


def request_history(keys, dt, manual):
    todo = []
    for k in keys:
        r = snapshot.get("rows", {}).get(k) or saved_rows.get(k)
        m = market(k)
        day = dt.astimezone(tz(m)).date().isoformat()
        if not r:
            r = {
                "code": k,
                "market": m,
                "ticker": k[2:],
                "stamp": dt.astimezone(tz(m)).isoformat(),
            }
        old = bars.get(k, [])
        need = needs_history(k) or inspection.stale_bars(old, day, m)
        close = final_quote(m, r["stamp"], dt)
        if close and (
            not old
            or old[-1][0] < r["stamp"][:10]
            or get("closed-" + k) != r["stamp"][:10]
        ):
            need = True
        if manual and len(old) < 101:
            need = True
        if need and (manual or time.monotonic() >= history_due.get(k, 0)):
            todo.append(r)
    return todo


async def scan_once(c, manual=False):
    scan.update(phase="检查报价", running=True, done=0, total=0)
    scan["revision"] += 1
    if manual:
        await refresh(c)
    dt = now()
    keys = codes() + ["sh000300"]
    for k, series in bars.items():
        if series:
            routes.sticky.setdefault(k, bar_source(series))
    todo = request_history(keys, dt, manual)
    if todo:
        scan.update(phase="补齐日线", total=len(todo))
        await enrich(c, todo)
        for r in todo:
            k = r["code"]
            day = dt.astimezone(tz(market(k))).date().isoformat()
            retry = needs_history(k) or inspection.stale_bars(
                bars.get(k), day, market(k)
            )
            history_due[k] = time.monotonic() + (60 if retry else 600)
    scan.update(phase="逐股回测")
    scan["revision"] += 1
    study = await inspection.evaluate_pool(stock_keys(), dict(bars), now())
    scan["result"] = study
    put("last-study", study)
    flags = inspection.concerns(
        coverage(
            dt,
            snapshot.get("offline", True),
            {m: active(m, dt) for m in ("CN", "US", "HK")},
        ),
        study,
    )
    scan.update(model="本机规则", flags=flags)
    model = os.getenv("GUANCHAO_MODEL", "")
    if model:
        scan["phase"] = "本地模型复核"
        try:
            scan["flags"] = await asyncio.wait_for(
                inspection.prioritize(model, flags, study), 15
            )
            scan["model"] = "本机模型已复核"
        except (
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            TimeoutError,
            httpx.HTTPError,
            OSError,
        ):
            scan["model"] = "模型不可用 · 已回退本机规则"
    scan["phase"] = "已完成"
    scan["checked"] = now().isoformat()


async def background(c):
    await first_poll.wait()
    while True:
        manual = wake.is_set()
        wake.clear()
        try:
            scan["queued"] = False
            await scan_once(c, manual)
        except Exception:
            scan.update(phase="本轮中断 · 稍后重试")
            logging.getLogger(__name__).exception("inspection")
        finally:
            scan.update(running=False)
            scan["revision"] += 1
        try:
            while True:
                try:
                    await asyncio.wait_for(wake.wait(), 60)
                    break
                except TimeoutError:
                    dt = now()
                    if (
                        not scan.get("checked")
                        or (
                            dt - datetime.fromisoformat(scan["checked"])
                        ).total_seconds()
                        >= 900
                        or request_history(codes() + ["sh000300"], dt, False)
                    ):
                        break
        except (ValueError, IndexError, TypeError):
            await asyncio.sleep(10)


async def research_watch(c):
    while True:
        try:
            await generate(c)
        except Exception as e:  # noqa: BLE001 - keep the independent report task alive
            status["research"] = "出稿等待 · " + type(e).__name__
            logging.getLogger(__name__).warning("research %s", type(e).__name__)
        await asyncio.sleep(30 if bars else 8)


mirror = nas_link.Mirror(sys.modules[__name__], ROOT / "local")
is_primary = False


async def run_local():
    """Only one engine owns automatic selections on this device."""
    c = app.state.client
    first_poll.clear()
    reconnect.clear()
    scan.update(phase="等待首轮报价", queued=False, checked=None)
    wake.clear()
    async with asyncio.TaskGroup() as group:
        for job in (
            watch,
            aux_watch,
            desk.loop,
            desk.capital.loop,
            background,
            dual.loop,
        ):
            group.create_task(job(c))
        for m in universe.MARKETS:
            group.create_task(scanner.loop(c, m))


@asynccontextmanager
async def lifespan(app):
    network = None
    if hasattr(sys, "getandroidapilevel"):
        import handset

        network = handset.transport()
    async with httpx.AsyncClient(
        trust_env=False, transport=network, headers={"User-Agent": "Mozilla/5.0"}
    ) as c:
        app.state.client = c
        update_task = None if is_primary else asyncio.create_task(channel.periodic())
        mirror.start()
        try:
            yield
        finally:
            async with mirror.change:
                await mirror.stop()
            if update_task:
                update_task.cancel()
                await asyncio.gather(update_task, return_exceptions=True)


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


@app.middleware("http")
async def local(request: Request, call_next):
    host = request.headers.get("host", "")
    if not request.client or request.client.host not in ("127.0.0.1", "::1"):
        return JSONResponse({"detail": "只允许本机连接"}, 403)
    if any(
        k in request.headers
        for k in ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-real-ip")
    ):
        return JSONResponse({"detail": "未启用代理访问"}, 403)
    if request.headers.get("sec-fetch-site") == "cross-site":
        return JSONResponse({"detail": "拒绝跨站请求"}, 403)
    if request.method != "GET":
        origin = request.headers.get("origin")
        if request.headers.get("x-desk") != "local" or (
            origin and origin != "http://" + host
        ):
            return JSONResponse({"detail": "仅限本地工作台"}, 403)
        length = request.headers.get("content-length", "0")
        if (
            not length.isdigit()
            or len(length) > 7
            or int(length) > 65536
            or "transfer-encoding" in request.headers
        ):
            return JSONResponse({"detail": "请求大小超限"}, 413)
    if (
        mirror.paired
        and request.method != "GET"
        and request.url.path.startswith(
            (
                "/api/handbook",
                "/api/auto/",
                "/api/v1/",
                "/api/inspect",
                "/api/sources/",
                "/api/paper",
                "/api/rule/",
                "/api/add/",
                "/api/legacy/",
                "/api/first/",
                "/api/generate",
                "/api/radar/",
            )
        )
    ):
        return JSONResponse(
            {"detail": "NAS 计划为只读，修改本机策略请先切换到独立模式"}, 409
        )
    response = await call_next(request)
    response.headers.update(
        {
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "X-Frame-Options": "DENY",
            "Cross-Origin-Resource-Policy": "same-origin",
            "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'; worker-src 'self'; connect-src 'self'",
        }
    )
    return response


@app.post("/api/sources/{mode}")
async def source_mode(mode: Literal["auto", "qq", "sina"]):
    put("preference", mode)
    return True


@app.get("/")
async def index():
    return FileResponse("static/index.html")


@app.get("/chart.js")
async def chart():
    return FileResponse("vendor/echarts.min.js")


app.mount("/static", StaticFiles(directory="static", check_dir=False), name="static")


def remember_minute(p, t, q, s):
    day = p.day.isoformat()
    if db.execute("select 1 from minutes where day=? and t=?", (day, t)).fetchone():
        return
    item = {"t": t, "q": q, "plan": p.model_dump(mode="json"), **s}
    with db:
        db.execute(
            "insert or ignore into minutes values(?,?,?)",
            (day, t, json.dumps(item, ensure_ascii=False)),
        )
        db.execute(
            "delete from minutes where day not in (select distinct day from minutes order by day desc limit 20)"
        )


def replay_days():
    return [
        row[0]
        for row in db.execute("select distinct day from minutes order by day desc")
    ] + (["sample"] if ARCHIVE.exists() else [])


def recorded(day, i):
    times = [
        r[0] for r in db.execute("select t from minutes where day=? order by t", (day,))
    ]
    if not times:
        fail("没有该日记录")
    limit = times[max(0, min(i, len(times) - 1))]
    history, log, seen = {}, [], set()
    for (raw,) in db.execute(
        "select payload from minutes where day=? and t<=? order by t", (day, limit)
    ):
        frame = json.loads(raw)
        history[frame["t"]] = frame["q"][SH]
        for k, msg in frame["events"].items():
            if k not in seen:
                log.append({"t": frame["t"], "msg": msg})
        seen = set(frame["events"])
    return {**frame, "history": history, "book": BOOK, "times": times, "log": log}


@app.get("/api/replay/{i}")
async def playback(i: int, day: str = "sample"):
    if day != "sample":
        return recorded(day, i)
    if not ARCHIVE.exists():
        fail("原始回放未随分享包分发")
    data = replay()
    frames = data["frames"]
    i = max(0, min(i, len(frames) - 1))
    frame = frames[i]
    h = {r["t"]: r["q"][SH] for r in frames[: i + 1]}
    s = evaluate(Plan(), frame["t"], frame["q"], h)
    return dict(
        **frame,
        **s,
        plan=data["plan"],
        history=h,
        book=BOOK,
        times=[r["t"] for r in frames],
        log=[r for r in data["log"] if r["t"] <= frame["t"]],
    )


@app.post("/api/nas/pair")
async def pair_nas(request: Request):
    try:
        code = (await request.json())["code"]
        if not isinstance(code, str) or len(code) > 4096:
            fail("请使用观潮 NAS 配对码")
        await mirror.switch(code)
    except (
        OSError,
        httpx.HTTPError,
        ValueError,
        TypeError,
        IndexError,
        KeyError,
        TimeoutError,
    ):
        fail("未能验证 NAS，请核对私网连接、时间与配对码。原配置已保留。")
    return True


@app.post("/api/nas/local")
async def independent():
    if mirror.paired:
        await mirror.switch(None)
    return True


@app.post("/api/scan/{m}")
async def rescan_market(m: str):
    if mirror.paired:
        mirror.kick.set()
        return True
    return scanner.request(m)


@app.post("/api/v1/ack/{day}/{idx}")
async def v1_ack(day: str, idx: int):
    if not dual.acknowledge(day, idx):
        fail("提醒已过期")
    return True


@app.post("/api/v1/leader/{day}/{code}")
async def v1_leader(day: str, code: str):
    if day != dual.s.get("day") or code not in dual.facts.get("pool", {}):
        fail("股票不在当日财务池")
    leaders = set(dual.s["leaders"])
    leaders.symmetric_difference_update({code})
    dual.save(dict(dual.s, leaders=sorted(leaders)))
    return True


@app.get("/api/state")
async def state():
    dt = now()
    p = plan()
    stamp = snapshot.get("stamp")
    old = (
        not stamp
        or (dt - datetime.fromisoformat(stamp)).total_seconds()
        > (12 if any(active(m, dt) for m in ("CN", "HK", "US")) else 180)
        or snapshot.get("offline")
    )
    t = hhmm(dt)
    h = (
        {int(k): v for k, v in snapshot.get("history", {}).items()}
        if stamp and stamp[:10] == dt.date().isoformat()
        else {}
    )
    q = snapshot.get("q", {}) if stamp and stamp[:10] == dt.date().isoformat() else {}
    opened = {m: active(m, dt) for m in ("CN", "HK", "US")}
    if opened["CN"]:
        q = {
            k: v
            for k, v in q.items()
            if k not in CORE or recent(snapshot.get("rows", {}).get(k), dt)
        }
        if SH not in q or SZ not in q:
            q.pop("amount", None)
    enabled = p.day == dt.date() and not old and opened["CN"] and SH in q
    first = get("first") == dt.strftime("%Y%m%d")
    s = live_plan(p, snapshot.get("t", t) if enabled else t, q, h, first)
    if not enabled or snapshot.get("t") != t:
        for w in s["windows"]:
            if w["status"] == "已触发":
                w["status"] = "待刷新" if enabled else "暂停"
        s["events"] = {}
    if p.day != dt.date():
        s.update(branch="待更新", at=None)
        for w in s["windows"]:
            w["status"] = "非计划日"
    logs = logrows(include_day=True)
    auction = get("auction", {})
    if auction.get("day") != dt.strftime("%Y%m%d"):
        auction = {}
    if old:
        q = {}
        s = evaluate(p, t, q, h, first)
        s["events"] = {}
        for w in s["windows"]:
            w["status"] = "暂停"

    visible_rows = (
        {k: v for k, v in rows().items() if k != "sh000300"} if not old else {}
    )
    health = coverage(dt, old, opened)
    book_state = ledger()
    result = dict(
        **s,
        planRev=desk.rev,
        handbook=desk.view(dt),
        universe=scanner.view(),
        v1=dual.view(),
        radar=[],
        trend=get("trend", "classic"),
        trendRule=strategy.PROFILES[get("trend", "classic")][1],
        inspection=inspection.live_summary(scan, health),
        routes=routes.summary(),
        coverage=health,
        radarAlerts=get("radarAlerts", False),
        history=h,
        plan=p,
        stamp=stamp,
        t=t,
        today=dt.date(),
        old=old,
        enabled=enabled,
        q=q,
        rows=visible_rows,
        discipline=CONFIG["discipline"],
        phase=phase(t),
        auction=auction,
        autoDay=get("autoDay"),
        version=get("planVersion"),
        status=status,
        opened=opened,
        first=first,
        log=logs,
        alertNow=dt.isoformat(),
        delivery=get("alertDelivery", {}),
        book=BOOK,
        count=len(codes()),
        rules=get("rules", {}),
        account=book_state,
        hasReplay=bool(replay_days()),
        replayDays=replay_days(),
        sources=providers.summary(snapshot.get("rows", {}) if not old else {}),
        preference=get("preference", "auto"),
        fresh=CONFIG["alerts"]["fresh"],
        rangeEnd=str(calendar("CN").last_session.date()),
    )
    return mirror.overlay(result)


@app.post("/api/radar/{flag}")
async def toggle_radar(flag: bool):
    put("radarAlerts", flag)
    return flag


@app.post("/api/inspect")
async def inspect_again():
    if scan["running"] or scan.get("queued"):
        return {"queued": False}
    if time.monotonic() < scan.get("nextManual", 0):
        fail("请稍后再检查，避免重复请求")
    scan.update(nextManual=time.monotonic() + 20, queued=True)
    wake.set()
    return {"queued": True}


@app.post("/api/refresh")
async def update():
    if mirror.paired:
        mirror.kick.set()
        return True
    await refresh(app.state.client)
    return True


@app.get("/api/current-plan")
async def current_plan():
    if mirror.paired:
        return mirror.overlay({}).get("handbook")
    return desk.view(now())


@app.post("/api/legacy/plan")
async def save(p: Plan):
    try:
        if not calendar("CN").is_session(p.day.isoformat()):
            fail("请选择有效的 A 股交易日")
    except ValueError:
        fail("日期超出交易日历覆盖范围")
    dt = now()
    if 915 <= hhmm(dt) < 1505 and calendar("CN").is_session(dt.date().isoformat()):
        fail("盘中禁止跨分支改写规则，请在复盘页记录纪律，收盘后新建版本")
    if p.day < dt.date() or (p.day == dt.date() and hhmm(dt) >= 1505):
        fail("不能追溯修改已结束的计划")
    if p == plan():
        return True
    rec = store.read("report", p.day.isoformat())
    if not rec:
        fail("请先生成该日研究计划，保持输入可追溯")
    for k, zone in [(BF, p.bf), (YK, p.yak)]:
        if zone[1] > round(rec["tech"][k]["px"] * CONFIG["risk"]["buyHigh"], 2):
            fail("买区不能高于原收盘上浮 1.5%")
    revised = research.revise(rec, p, dt)
    i = store.add("report", p.day.isoformat(), dt, revised)
    register(p, "manual", dt, i)
    put("autoDay", None)
    put("first", None)
    put("branch", {})
    return True


@app.get("/api/legacy/draft")
async def draft():
    r = rows()
    if not all(
        k in r
        and "ma" in r[k]
        and bars[k][-1][0] == r[k]["stamp"][:10]
        and r[k]["stamp"][11:16] >= "15:00"
        for k in [SH, CY, KC, BF, YK]
    ):
        fail("等待日线数据加载")
    stamp = r[SH]["stamp"][:10]
    if (
        any(r[k]["stamp"][:10] != stamp for k in [CY, KC, BF, YK])
        or r[SH]["stamp"][11:16] < "15:00"
    ):
        fail("等待同日收盘数据")
    cal = calendar("CN")
    try:
        d = str(cal.next_session(stamp).date())
    except ValueError:
        fail("缺少下一交易日日历，请先更新")
    if d < now().date().isoformat():
        fail("行情过期，请刷新")
    return {
        "day": d,
        "line": r[SH]["ma"],
        "recovery": r[SH]["ma5"],
        "growth": r[CY]["ma5"],
        "star": r[KC]["ma"],
        "bfHigh": round(r[BF]["px"] * 1.015, 2),
        "yakHigh": round(r[YK]["px"] * 1.015, 2),
    }


@app.post("/api/first/{flag}")
async def confirm(flag: bool):
    dt = now()
    if flag and (dt.date() != plan().day or not 1045 <= hhmm(dt) < 1345):
        fail("仅允许在计划日首笔窗口开始后、补仓窗口结束前确认")
    store.add(
        "first",
        dt.date().isoformat(),
        dt,
        {"value": flag, "version": get("planVersion")},
    )
    put("first", plan().day.strftime("%Y%m%d") if flag else None)
    return True


@app.post("/api/add/{code}")
async def add(code: str):
    if not re.fullmatch(r"(?:(?:sh|sz)\d{6}|hk\d{5}|us[A-Z]{1,6})", code):
        fail("代码格式错误")
    if code == "sh000300":
        fail("该指数已用于基准对照")
    if code in DEFAULT or code in get("extra", []):
        return True
    if len(set(DEFAULT + get("extra", []))) >= 150:
        fail("观察池已满")
    c = app.state.client
    results = await asyncio.gather(
        *(sources.pull(c, k, [code]) for k in ("qq", "sina")), return_exceptions=True
    )
    r = sources.select(
        {k: v for k, v in zip(("qq", "sina"), results) if isinstance(v, dict)},
        now(),
        {m: active(m, now()) for m in ("CN", "HK", "US")},
    )
    if code not in r:
        fail("没有匹配的有效行情")
    put("extra", list(dict.fromkeys(get("extra", []) + [code])))
    snapshot.setdefault("rows", {}).update(r)
    saved_rows[code] = r[code]
    wake.set()
    return True


class Rule(BaseModel):
    lo: PositiveFloat
    hi: PositiveFloat
    kind: Literal["range", "above", "below", "time"] = "range"
    start: int = Field(0, ge=0, lt=2400)
    end: int = Field(2400, gt=0, le=2400)
    minutes: int = Field(0, ge=0, le=120)
    level: Literal["红", "橙", "黄"] = "黄"
    model_config = {"allow_inf_nan": False}  # noqa: RUF012


@app.put("/api/rule/{code}")
async def rule(code: str, r: Rule):
    if (
        code not in codes()
        or r.lo > r.hi
        or r.start >= r.end
        or r.start % 100 > 59
        or r.end % 100 > 59
    ):
        fail("请核对提醒区间")
    store.tracks.pop(code, None)
    put("rules", {**get("rules", {}), code: r.model_dump()})
    return True


@app.delete("/api/rule/{code}")
async def remove(code: str):
    rules = get("rules", {})
    rules.pop(code, None)
    put("rules", rules)
    return True


def ledger():
    return store.book(now())


class Order(BaseModel):
    code: str
    qty: int = Field(gt=0, le=1000000, strict=True)
    side: Literal["buy", "sell"]
    price: PositiveFloat
    nonce: str = Field(min_length=8, max_length=80)
    reason: str = Field("", max_length=300)
    confirm: bool = False


@app.post("/api/paper")
async def paper(o: Order):
    if db.execute("select 1 from fills where nonce=?", (o.nonce,)).fetchone():
        return True
    r = snapshot.get("rows", {}).get(o.code)
    dt = now()
    if not r or o.code in CORE[:4] + ["sh000300"] or r["px"] != o.price:
        fail("报价已变化，请重新核对")
    if snapshot.get("offline") or not recent(r, dt):
        fail("缺少有效新鲜行情")
    n = o.qty if o.side == "buy" else -o.qty
    rule = "manual"
    if market(o.code) == "CN":
        live = desk.view(dt) or {}
        hit = next(
            (
                x
                for x in live.get("actions", [])
                if x["code"] == o.code
                and x["side"] == o.side
                and abs(n) <= x["qty"]
                and x["px"] == r["px"]
            ),
            None,
        )
        rule = "manual7-" + hit["why"] if hit else None
        if not rule:
            if not o.confirm or not o.reason.strip():
                fail("偏离计划，需二次确认并记录原因")
            rule = "override"
    try:
        f = store.trade(o.nonce, o.code, n, r, dt, rule, get("planVersion"), o.reason)
        if f and rule and rule.startswith("manual7-") and n > 0:
            desk.stops[o.code] = dict(
                since=f["stamp"], stop=hit["stop"], goal=hit["goal"], main=True
            )
            desk.save("stop", desk.stops)
        return f
    except ValueError as exc:
        fail(str(exc))


@app.get("/api/report")
async def report(i: int | None = None):
    return {
        "current": store.read("report", i=i),
        "versions": store.list("report"),
        "status": status,
        "source": get("planSource"),
        "version": get("planVersion"),
    }


@app.post("/api/generate")
async def regenerate():
    dt = now()
    if 915 <= hhmm(dt) < 1505 and calendar("CN").is_session(dt.date().isoformat()):
        fail("盘中冻结，收盘后再生成")
    try:
        v = await generate(app.state.client, True)
        if not v:
            fail(status.get("research", "缺完整收盘数据"))
        return v
    except ValueError as e:
        fail(str(e))


@app.get("/api/audit")
async def audit():
    return store.audit()


@app.get("/api/evidence/{i}")
async def evidence(i: int):
    row = db.execute("select payload from evidence where id=?", (i,)).fetchone()
    if not row:
        fail("无历史证据")
    obj = json.loads(row[0])
    if obj["version"]:
        obj["plan"] = store.read("plan", i=obj["version"])
    return obj


@app.post("/api/auto/{flag}")
async def auto(flag: bool):
    d = desk.current
    if flag and (
        not d
        or d["day"] != str(now().date())
        or hhmm(now()) >= 1430
        or not desk.fresh_session
    ):
        fail("仅可在交易日当天 14:30 前启用")
    desk.automation = d["day"] if flag else None
    desk.save("simulate", desk.automation)
    return True


@app.post("/api/handbook")
async def edit_day(request: Request):
    try:
        desk.edit(await request.json(), now())
        return True
    except (TypeError, ValueError, KeyError, AttributeError, OverflowError) as e:
        fail(str(e)[:120])


@app.get("/api/wave")
async def wave7():
    return desk.wave()


@app.get("/api/handbook")
async def versions7():
    return desk.reports


class Discipline(BaseModel):
    day: date
    event: str = Field(min_length=2, max_length=200)
    text: str = Field(min_length=2, max_length=200)


@app.post("/api/discipline")
async def discipline(d: Discipline):
    if d.day > now().date():
        fail("不能引用未来事件")
    return store.add(
        "discipline",
        d.day.isoformat(),
        now(),
        dict(
            **d.model_dump(mode="json"),
            samples=len(store.list("review")),
            version=get("planVersion"),
        ),
    )


@app.post("/api/mapping")
async def mapping(maps: dict[str, list[str]]):
    if set(maps) != set(CONFIG["maps"]) or any(
        len(v) > 12 or any(k not in codes() + adapter.EXTRA for k in v)
        for v in maps.values()
    ):
        fail("请使用已接入的市场映射与自选代码")
    store.add("mapping", now().date().isoformat(), now(), maps)
    put("maps", maps)
    return True


@app.get("/api/history/{before}")
async def older_alerts(before: int):
    return db.execute(
        "select id,stamp,msg from alerts where id<? order by id desc limit 100",
        (before,),
    ).fetchall()


@app.get("/api/alerts/{after}/{through}")
async def alert_page(after: int, through: int):
    return db.execute(
        "select id,stamp,msg,k,day from alerts where id>? and id<=? order by id limit 100",
        (after, through),
    ).fetchall()


@app.get("/api/tick")
async def tick():
    remote = mirror.view if mirror.paired else {}
    return {
        "build": "MoneyEarn-" + CONFIG["version"],
        "revision": scan["revision"],
        "planRev": remote.get("planRev", desk.rev),
        "universe": remote.get("universe", {}).get("rev", scanner.revision),
        "v1rev": remote.get("v1", {}).get("rev", dual.rev),
        "stamp": remote.get("stamp", snapshot.get("stamp")),
        "nas": mirror.info(),
        "old": mirror.info()["stale"]
        if mirror.paired
        else snapshot.get("offline", True),
        "last": db.execute("select max(id) from alerts").fetchone()[0] or 0,
        "version": get("planVersion"),
    }


@app.get("/api/export/{i}")
async def export(i: int):
    data = store.read("report", i=i)
    if not data:
        fail("不存在的版本")
    return JSONResponse(
        data, headers={"Content-Disposition": f"attachment; filename=plan-{i}.json"}
    )


@app.get("/api/version/{i}")
async def version(i: int):
    return store.read("plan", i=i)


@app.get("/demo")
async def demonstration():
    return FileResponse("offline.html")


@app.get("/api/interfaces")
async def interfaces():
    from extensions import AsOfSample, Narrative, OrderDraft

    return {
        cls.__name__: cls.model_json_schema()
        for cls in (OrderDraft, AsOfSample, Narrative)
    }


@app.get("/api/study/{code}")
async def study(code: str, bps: int = 10):
    if code not in codes() or not 0 <= bps <= 100:
        fail("代码或成本参数无效")
    raw = bars.get(code, [])
    # Exclude today's bar even after close, in the symbol's market time.
    cutoff = now().astimezone(tz(market(code))).date().isoformat()
    if raw and inspection.stale_bars(raw, cutoff, market(code)):
        fail("缺前一交易日日线，等待更新或核实停牌")
    try:
        return dict(
            **strategy.study(raw, cutoff, bps),
            source="新浪未复权" if raw and raw[-1][-1] == "sina_raw" else "腾讯日线",
        )
    except (IndexError, TypeError, ValueError, ZeroDivisionError, OverflowError):
        fail("日线不完整或顺序异常，已停止评估")


@app.post("/api/trend/{profile}")
async def trend(profile: str):
    if profile not in strategy.PROFILES:
        fail("未知策略")
    put("trend", profile)
    return {"trend": profile}


consult_lock = asyncio.Lock()


@app.post("/api/consult")
async def consult(request: Request):
    import models

    if consult_lock.locked():
        return {"ok": False, "error": "已有复核请求，请等待本次结束"}
    async with consult_lock:
        try:
            data = await request.json()
            return {"ok": True, **(await models.consult(data))}
        except models.Unavailable as e:
            return {"ok": False, "error": str(e)}
        except (ValueError, TypeError):
            return {"ok": False, "error": "请求格式错误"}


@app.post("/api/wind-check")
async def wind_check():
    import models

    return await models.connectivity()


@app.get("/api/update")
async def update_status():
    return channel.info


@app.post("/api/update/{action}")
async def update_action(
    action: Literal[
        "check", "download", "install", "auto", "manual", "mirror", "direct", "smart"
    ],
):
    if channel.busy.locked() or (
        getattr(channel, "job", None) and not channel.job.done()
    ):
        raise HTTPException(409, "更新任务进行中")
    if action in ("check", "download"):
        if action == "download" and not (
            channel.info["available"] and channel.info["device"]
        ):
            raise HTTPException(409, "没有适配此系统的新版本")
        channel.job = asyncio.create_task(
            channel.check() if action == "check" else channel.download()
        )
        await asyncio.sleep(0)
    elif action == "install":
        try:
            return await asyncio.to_thread(channel.approve)
        except Exception:
            raise HTTPException(409, "安装包校验失败或已过期，请重新检查") from None
    else:
        if action in ("auto", "manual"):
            channel.info["auto"] = action == "auto"
        else:
            channel.info["mode"] = "auto" if action == "smart" else action
        channel.save()
    return channel.info
