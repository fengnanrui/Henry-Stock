"""Passive NAS session audit. Never fetch prices or write to the trading ledger."""

import asyncio
import json
import logging
import re
from collections import Counter, deque
from datetime import date, datetime, timedelta
from functools import lru_cache
from statistics import fmean, median

import feeds
import universe

LOG = logging.getLogger(__name__)
MINUTE = timedelta(minutes=1)
PHASES = {"triggered": "突破", "stop": "止损", "target": "止盈"}
LEVELS = "created entry stop target"
SCALARS = (
    "at day basis total read valid missing count waiting rejected recovered cached "
    "deferredSlots refillAfter refillPending closingPending"
)
LIMIT = 8 * 1024 * 1024  # per market/session, only for detailed observation traces
SCHEMA = "guanchao-nas-audit/1"


def pick(row, fields):
    return {k: row[k] for k in fields.split() if k in row}


def parse(value):
    t = datetime.fromisoformat(value)
    if t.tzinfo is None:
        raise ValueError("missing quote timezone")
    return t.astimezone(feeds.CN)


def fresh(stamp, now, seconds=30):
    return bool(stamp and 0 <= (now - parse(stamp)).total_seconds() <= seconds)


def common(code):
    return code.startswith(("sh60", "sz00", "sz30"))


class Session:
    """Exchange-local trading date, Beijing timestamps including US rollover."""

    def __init__(self, market, day, cal):
        self.market, self.day = market, day
        self.open = cal.session_open(day).to_pydatetime().astimezone(feeds.CN)
        self.close = cal.session_close(day).to_pydatetime().astimezone(feeds.CN)
        self.start = self.open - {"CN": 15, "HK": 30, "US": 0}[market] * MINUTE
        self.end = self.close + (10 if market == "HK" else 0) * MINUTE
        self.final = self.close + (25 if market == "CN" else 20) * MINUTE
        self.ranges = [(self.open, self.close)]
        if cal.session_has_break(day):
            self.ranges = [
                (
                    self.open,
                    cal.session_break_start(day).to_pydatetime().astimezone(feeds.CN),
                ),
                (
                    cal.session_break_end(day).to_pydatetime().astimezone(feeds.CN),
                    self.close,
                ),
            ]

    def regular(self, t):
        return any(a <= t < b for a, b in self.ranges)

    def event_time(self, stamp):
        if stamp[4:5] == "-":
            return parse(stamp)
        # Legacy alerts contain month/day in Beijing but day is exchange local.
        for year in {self.open.year, self.close.year}:
            if stamp[:5] in (self.open.strftime("%m-%d"), self.close.strftime("%m-%d")):
                t = parse(f"{year}-{stamp}+08:00")
                if self.open.date() <= t.date() <= self.close.date():
                    return t
        raise ValueError("alert day mismatch")


@lru_cache(maxsize=24)
def session(market, day):
    cal = feeds.calendar(market)
    if cal.is_session(day):
        return Session(market, day, cal)


def transition(plan, phase, px):
    """Independent of the scanner's advance() implementation."""
    if phase == "watch":
        if px <= plan["stop"] or px >= plan["target"]:
            return "invalid"
        if px >= plan["entry"]:
            return "triggered"
    if phase == "triggered":
        if px <= plan["stop"]:
            return "stop"
        if px >= plan["target"]:
            return "target"
    return phase


def check_rank(scan):
    """Reconstruct slots at batch completion, even when an exit intervened."""
    leaders = scan["leaders"] + scan.get("rankTail", [])
    waiting = scan["nextUp"]
    if len({r["code"] for r in leaders}) != len(leaders) or leaders != sorted(
        leaders, key=lambda p: (-p["score"], p["code"])
    ):
        return "排名顺序异常"
    if waiting != sorted(waiting, key=lambda p: (-p["score"], p["code"])):
        return "候补次序不符"
    ranked = list({r["code"]: r for r in leaders + waiting}.values())
    t = parse(scan["at"])
    done = [p for p in scan["ended"] if parse(p["seen"]) <= t]
    active = scan["plans"] + [p for p in scan["ended"] if p not in done]
    old = [p for p in active if p["created"] != scan["at"]]
    new = [p for p in active if p["created"] == scan["at"]]
    if any(p["code"] not in {r["code"] for r in ranked} for p in new):
        return "新计划超出保留排名，无法复算"
    held = {p["code"] for p in old + done}
    eligible = [r for r in ranked if r["code"] not in held]
    slots = max(0, 5 - scan.get("deferredSlots", 0) - len(old))
    if {p["code"] for p in new} != {r["code"] for r in eligible[:slots]}:
        return "入选与可用席位不符"
    if [r["code"] for r in eligible[slots : slots + 5]] != [r["code"] for r in waiting]:
        return "候补次序不符"
    for p in new:
        row = next(r for r in ranked if r["code"] == p["code"])
        if pick(p, LEVELS) != pick(universe.make_plan(row, scan["day"], t), LEVELS):
            return "初始锁价不符"
        if scan.get("refillAfter") and parse(row["stamp"]) < parse(scan["refillAfter"]):
            return "补位使用了过期报价"


def refills(plans):
    """FIFO pairs are observations of vacancies, not links between securities."""
    events = []
    for k, plan in plans.items():
        events.append((parse(plan["created"]), 1, k))
        if plan["phase"] in ("invalid", "stop", "target") and plan.get("seen"):
            events.append((parse(plan["seen"]), 0, k))
    pending, matches = deque(), []
    for t, created, k in sorted(events):
        if not created:
            pending.append((t, k))
        elif pending:
            ts, old = pending.popleft()
            matches.append([old, k, round((t - ts).total_seconds(), 1)])
    return matches, [k for _, k in pending]


def compare(paths):
    moves, drawdowns = [], []
    for p in paths.values():
        if p.get("close"):
            moves.append((p["close"] / p["price"] - 1) * 100)
            if p["samples"] > 1:
                drawdowns.append(p["drawdown"])
    return {
        "signals": len(paths),
        "closed": len(moves),
        "positive": sum(x > 0 for x in moves),
        "meanPct": round(fmean(moves), 3) if moves else None,
        "medianPct": round(median(moves), 3) if moves else None,
        "drawdownPct": round(100 * min(drawdowns), 3) if drawdowns else None,
    }


class Audit:
    def __init__(self, window, state=None):
        self.w = window
        self.trace = []
        self.s = state or {
            "schema": SCHEMA,
            "market": window.market,
            "day": window.day,
            "start": window.start.isoformat(),
            "close": window.close.isoformat(),
            "deadline": window.final.isoformat(),
            "final": False,
            "samples": 0,
            "minutes": {},
            "faults": [],
            "gaps": [],
            "engineGaps": [],
            "scans": [],
            "plans": {},
            "expected": {},
            "ledger": {},
            "paths": {"original": {}, "v1": {}},
            "v1": {},
            "status": {},
        }

    def fault(self, text):
        if text not in self.s["faults"] and len(self.s["faults"]) < 100:
            self.s["faults"].append(text)

    def enter(self, mode, code, ts, px):
        if self.w.market == "CN" and common(code) and px > 0:
            self.s["paths"][mode].setdefault(
                code,
                {
                    "price": px,
                    "at": ts,
                    "seen": ts,
                    "peak": px,
                    "samples": 0,
                    "drawdown": 0,
                },
            )

    def price(self, code, ts, px, now):
        # Use the same sequence of observed market prices for both cohorts.
        for paths in self.s["paths"].values():
            p = paths.get(code)
            if not p or not ts or not px or px <= 0:
                continue
            t = parse(ts)
            if t <= parse(p["seen"]) or t > now:
                continue
            if t >= self.w.close:
                if not universe.closing_quote("CN", ts, self.w.close):
                    continue
                p["close"] = px
            elif not self.w.regular(t) or not fresh(ts, now):
                continue
            peak = max(p["peak"], px)
            p.update(
                peak=peak,
                seen=ts,
                samples=p["samples"] + 1,
                drawdown=min(p["drawdown"], px / peak - 1),
            )

    def quotes(self, rows, now):
        for k in set(self.s["paths"]["original"]) | set(self.s["paths"]["v1"]):
            q = rows.get(k)
            if q and not q.get("conflict") and (q.get("volume") or 0) > 0:
                self.price(k, q["stamp"], q["px"], now)

    def plan(self, p, now):
        s, k = self.s, p["code"]
        prior = s["plans"].get(k)
        if prior == p:
            return
        if prior and pick(p, LEVELS) != pick(prior, LEVELS):
            self.fault(k + " 锁价漂移")
        if p["day"] != self.w.day or not p["stop"] < p["entry"] < p["target"]:
            self.fault(k + " 日期或阈值错误")
        phase = prior["phase"] if prior else "watch"
        ts = parse((prior or {}).get("seen") or p["created"])
        # An entry and an exit may occur between two reads. The immutable
        # receipt is then the only valid evidence of the entry price.
        rows = []
        if phase == "watch" and p.get("triggerQuote"):
            rows.append((p["triggerQuote"], True))
        if p.get("seen") and (not rows or rows[0][0]["seen"] != p["seen"]):
            rows.append((p, False))
        for quote, receipt in rows:
            seen, px = parse(quote["seen"]), quote["last"]
            if seen <= ts or seen > now or not self.w.regular(seen) or not 0 < px < 1e8:
                self.fault(k + " 报价时序或价格异常")
                continue
            ts = seen
            changed = transition(prior or p, phase, px)
            self.trace.append(
                [
                    now.isoformat(),
                    k,
                    quote["seen"],
                    px,
                    quote.get("provider"),
                    changed,
                    receipt,
                ]
            )
            if changed != phase and changed in PHASES:
                key = f"scan82-{k}-{changed}"
                s["expected"][key] = {
                    "seen": quote["seen"],
                    "price": px,
                    "receipt": receipt,
                }
                if changed == "triggered":
                    self.enter("original", k, quote["seen"], px)
            phase = changed
            self.price(k, quote["seen"], px, now)
        if phase != p["phase"]:
            self.fault(f"{k} 阶段复算 {phase} 与实际 {p['phase']} 不符")
        s["plans"][k] = dict(p)

    def batch(self, scan, now):
        s = self.s
        if scan["day"] != self.w.day:
            if scan["day"] > self.w.day and now >= self.w.close:
                s["next"] = {
                    **pick(scan, SCALARS),
                    "plans": [pick(x, "code " + LEVELS) for x in scan["plans"]],
                }
            return
        if not s["scans"] or s["scans"][-1]["at"] != scan["at"]:
            if scan["read"] + scan["missing"] != scan["total"] or (
                scan["valid"] + sum(scan["rejected"].values()) != scan["read"]
            ):
                self.fault("扫描数量不平")
            error = check_rank(scan)
            if error:
                self.fault(scan["at"] + " " + error)
            s["scans"].append(
                {
                    **pick(scan, SCALARS + " rankTail"),
                    "check": error,
                    "leaders": [[x["code"], x["score"]] for x in scan["leaders"]],
                    "nextUp": [x["code"] for x in scan["nextUp"]],
                    "locks": [x["code"] for x in scan["plans"]],
                }
            )
        plans = scan["plans"] + scan["ended"]
        keys = {p["code"] for p in plans}
        if len(plans) != len(keys) or len(scan["plans"]) > 5:
            self.fault("计划重复或超额")
        if s["plans"].keys() - keys:
            self.fault("计划无退出记录却消失")
        for p in plans:
            self.plan(p, now)

    def dual(self, v, now):
        if v.get("day") != self.w.day:
            return
        self.s["v1"] = {
            **pick(
                v, "at phase market locked blocks cap orders counts auction samples"
            ),
            "rounds": {
                name: {
                    **pick(r, "at counts checks"),
                    "codes": [x["code"] for x in r["ranked"]],
                }
                for name, r in v["rounds"].items()
            },
            "notices": [
                f"v1-{a['id']}-{int(repeat)}"
                for a in v["alerts"]
                for repeat in (False, True)
                if a["sent"] and (not repeat or a["repeat"])
            ],
        }
        sides = Counter(x["side"] for x in v["orders"])
        if sides["买"] > 2 or sides["卖"] > 3 or len(v["ranked"]) > 10:
            self.fault("V1 笔数或候选超额")
        for o in v["orders"]:
            if o["side"] == "买":
                clock = o["time"][:5]
                if not ("10:45" <= clock <= "11:30" or "13:00" <= clock < "14:30"):
                    self.fault("V1 买入时段错误")
                if o["reason"] != "加仓":
                    self.enter(
                        "v1", o["code"], f"{v['day']}T{o['time']}+08:00", o["price"]
                    )
        self.quotes({k: x.get("quote") for k, x in v.get("inputs", {}).items()}, now)

    def sample(self, app, now):
        w, s = self.w, self.s
        m, live = w.market, w.regular(now)
        prev = s["status"]
        stamp = app.snapshot.get("stamp")
        engine = not app.snapshot.get("offline") and fresh(
            stamp, now, 12 if live else 180
        )
        scan = app.scanner.results.get(m)
        if scan:
            self.batch(scan, now)
        if m == "CN":
            self.dual(app.dual.s, now)
        v1 = s["v1"].get("at")
        active = scan["plans"] if scan and scan["day"] == w.day else []
        count = sum(fresh(p.get("seen"), now) for p in active)
        issues = []
        if m in app.scanner.errors:
            issues.append("扫描失败")
        if live:
            if not engine:
                issues.append("行情暂停")
            if not scan or scan["day"] != w.day:
                issues.append("当日计划未就绪")
            elif scan["missing"]:
                issues.append("目录缺报")
            if (
                scan
                and not fresh(scan["at"], now, 540)
                and m not in app.scanner.progress
            ):
                issues.append("扫描超过 9 分钟")
            for start, end in w.ranges:
                if not start <= now < end:
                    continue
                last = parse(prev["at"]) if prev else now
                mark = parse(prev["engineAt"]) if prev.get("engineAt") else start
                if mark < start or last < start:
                    mark = start
                end_mark = parse(stamp) if stamp and parse(stamp) > mark else now
                if end_mark - mark > timedelta(seconds=30):
                    key = mark.isoformat()
                    gaps = s["engineGaps"]
                    if gaps and gaps[-1][0] == key:
                        gaps[-1][1] = end_mark.isoformat()
                    elif len(gaps) < 100:
                        gaps.append([key, end_mark.isoformat()])
            if count < len(active):
                issues.append("计划报价缺失或超过 30 秒")
            if m == "CN" and not fresh(v1, now, 35):
                issues.append("V1 未刷新")
        at = now.isoformat()
        s["status"] = {
            "day": w.day,
            "at": at,
            "regular": live,
            "engineAt": stamp,
            "engineFresh": engine,
            "active": len(active),
            "fresh": count if live else None,
            "scanAt": scan.get("at") if scan else None,
            "issues": issues,
        }
        if prev and now <= w.end + MINUTE:
            last = parse(prev["at"])
            gap = round((now - last).total_seconds(), 2)
            s["maxInterval"] = max(gap, s.get("maxInterval", 0))
            if last >= w.start and gap > 12 and len(s["gaps"]) < 100:
                s["gaps"].append([prev["at"], at, gap])
        s["samples"] += 1
        if issues:
            counters = s.setdefault("warnings", {})
            for message in issues:
                warning = counters.setdefault(message, {"first": at, "samples": 0})
                warning.update(last=at, samples=warning["samples"] + 1)
        if w.start <= now < w.end + MINUTE:
            minute = now.strftime("%H:%M")
            flags = {"observed"}
            if live:
                if engine:
                    flags.add("engine")
                if count:
                    flags.add("fresh")
                if count == len(active) and active:
                    flags.add("all")
                if m == "CN" and fresh(v1, now, 35):
                    flags.add("v1")
            s["minutes"][minute] = sorted(flags.union(s["minutes"].get(minute, [])))

    def coverage(self, now):
        w, s = self.w, self.s
        expected = int((w.end - w.start) / MINUTE) + 1
        slots = [w.start + i * MINUTE for i in range(expected)]
        elapsed = [t for t in slots if t + MINUTE <= now]
        regular = [t.strftime("%H:%M") for t in elapsed if w.regular(t)]
        missing = [
            t.strftime("%H:%M")
            for t in elapsed
            if t.strftime("%H:%M") not in s["minutes"]
        ]
        flags = Counter(flag for k in regular for flag in s["minutes"].get(k, []))
        return {
            "total": expected,
            "elapsed": len(elapsed),
            "observed": len(elapsed) - len(missing),
            "missing": missing,
            "regular": len(regular),
            "engine": flags["engine"],
            "fresh": flags["fresh"],
            "allFresh": flags["all"],
            "v1": flags["v1"] if w.market == "CN" else None,
            "stale": [k for k in regular if "fresh" not in s["minutes"].get(k, [])],
        }

    def reconcile(self, db, now):
        w, s = self.w, self.s
        issues = list(s["faults"])
        events = {}
        rows = db.execute(
            "SELECT id,k,stamp,msg FROM alerts WHERE day=? AND "
            "(k LIKE 'scan82-%' OR k LIKE 'v1-%') ORDER BY id",
            (w.day,),
        )
        for ident, k, stamp, msg in rows:
            market = "CN" if k.startswith("v1-") else feeds.market(k[7:])
            if market == w.market:
                events[k] = {"id": ident, "stamp": stamp, "msg": msg}
        if s["ledger"].keys() - events.keys():
            self.fault("已入库提醒消失")
            issues.append("已入库提醒消失")
        s["ledger"] = events
        expected = set(s["expected"]) | set(s["v1"].get("notices", []))
        for k in sorted(expected - events.keys()):
            issues.append("缺入库 " + k)
        for k in sorted(events.keys() - expected):
            issues.append("未能复算 " + k)
        lags, counts = [], Counter()
        for k, e in events.items():
            if k.startswith("v1-"):
                counts["v1"] += 1
                continue
            phase = k.rsplit("-", 1)[1]
            counts[phase] += 1
            q = s["expected"].get(k)
            if not q:
                continue
            try:
                lag = (w.event_time(e["stamp"]) - parse(q["seen"])).total_seconds()
                px = re.search(r" · " + PHASES[phase] + r" ([0-9.eE+-]+) · ", e["msg"])
                if not px or float(px[1]) != q["price"] or not 0 <= lag <= 30:
                    raise ValueError("price/time")
                lags.append(lag)
            except (KeyError, ValueError):
                issues.append("触发价格或时刻不符 " + k)
        s["events"] = {k: counts[k] for k in [*PHASES, "v1"]}
        s["events"].update(
            verified=len(lags),
            recomputed=len(s["expected"]),
            medianSec=median(lags) if lags else None,
            maxSec=max(lags, default=None),
        )
        s["coverage"] = c = self.coverage(now)
        s["refills"], s["vacant"] = refills(s["plans"])
        s["comparison"] = (
            {k: compare(v) for k, v in s["paths"].items()} if w.market == "CN" else {}
        )
        s["final"] = now >= w.final
        s["at"] = now.isoformat()
        if c["missing"]:
            issues.append("分钟记录缺口")
        if c["engine"] < c["regular"]:
            issues.append("正常引擎快照有缺口")
        if c["stale"]:
            issues.append("新鲜计划报价有缺口")
        if s["gaps"]:
            issues.append("两次采样间隔超过 12 秒")
        if s["engineGaps"]:
            issues.append("连续交易时段引擎更新间隔超过 30 秒")
        if s["final"]:
            if not any(x["basis"] == w.day and x["valid"] for x in s["scans"]):
                issues.append("无盘中有效排名")
            nxt = s.get("next", {})
            if not nxt or nxt.get("closingPending") or not nxt.get("valid"):
                issues.append("次日扫描待确认")
            elif not nxt.get("plans"):
                issues.append("次日计划为空")
            if any(r["missing"] for r in s["scans"][-1:]):
                issues.append("末批行情尚有缺报")
            if w.market == "CN":
                v = s["v1"]
                if (
                    not v.get("locked")
                    or not {"09:25", "10:00"} <= v.get("rounds", {}).keys()
                ):
                    issues.append("V1 竞价定档或两轮筛选缺失")
                if c["v1"] < c["regular"]:
                    issues.append("V1 运行记录有缺口")
        s["issues"] = list(dict.fromkeys(issues))

    def report(self):
        s = self.s
        c, e = s["coverage"], s["events"]
        stage = "收盘复核" if s["final"] else "采集中"
        issues = "、".join(s["issues"]) or "无"
        out = [
            f"# 观潮 NAS · {s['day']} {universe.MARKETS[s['market']]} · {stage}",
            f"\n截至 {s['at']} 北京时间。交易日按交易所本地日期，以下仅核验本机模拟账本。",
            f"\n**待核查**　{issues}",
            (
                f"\n已过分钟 {c['observed']}/{c['elapsed']}，全窗口 {c['total']} 分钟，含午休与收盘分钟。"
                f"连续交易 {c['regular']} 分钟，其中引擎正常 {c['engine']}，至少一份计划报价在 30 秒内 "
                f"{c['fresh']}，全部在监测计划同时新鲜 {c['allFresh']}。采样空档 {len(s['gaps'])} 段。"
            ),
            (
                f"\n扫描记录 {len(s['scans'])} 批，计划 {len(s['plans'])} 份，补位 {len(s['refills'])} 次。"
                f"买入观察 {e['triggered']}、止损 {e['stop']}、止盈 {e['target']}。独立复算 "
                f"{e['recomputed']} 条，核对价格和时刻一致 {e['verified']} 条。"
            ),
        ]
        if s["scans"]:
            r = s["scans"][-1]
            out.append(
                f"\n末批 {r['at']} 读取 {r['read']}/{r['total']}，有效 {r['valid']}，"
                f"缺报 {r['missing']}，候选 {r['count']}，候补 {r['waiting']}。"
            )
        if s.get("next"):
            r = s["next"]
            out.append(
                f"\n下一交易日 {r['day']} 待观察代码 "
                + "、".join(p["code"] for p in r["plans"])
            )
        if s["plans"]:
            out.extend(
                [
                    "\n|代码|入场|止损|目标|末次状态|触发报价|末次报价|",
                    "|---|---:|---:|---:|---|---:|---:|",
                ]
            )
            for k, p in s["plans"].items():
                first = s["expected"].get(f"scan82-{k}-triggered", {}).get("price", "—")
                out.append(
                    f"|{k}|{p['entry']}|{p['stop']}|{p['target']}|{p['phase']}|{first}|{p.get('last') or '—'}|"
                )
        if s["ledger"]:
            out.extend(
                [
                    "\n|记账时间（北京）|标的|信号|行情时间|价格|",
                    "|---|---|---|---|---:|",
                ]
            )
            for key, row in s["ledger"].items():
                if key.startswith("v1-"):
                    out.append(f"|{row['stamp']}|V1|{key}|—|—|")
                else:
                    code, _, phase = key[7:].rpartition("-")
                    q = s["expected"].get(key, {})
                    out.append(
                        f"|{row['stamp']}|{code}|{PHASES.get(phase, '待核对')}|{q.get('seen', '缺')}|{q.get('price', '缺')}|"
                    )
        if s["refills"]:
            out.append("\n按空位先后配对，间隔取退出行情到计划创建的时间，仅供追查。")
            out.extend(f"- {a} → {b}，约 {n} 秒" for a, b, n in s["refills"])
        if s["comparison"]:
            v = s["v1"]
            out.append(
                f"\nV1 定档 {v.get('market', {}).get('tier', '待定')}，"
                f"仓位上限 {v.get('cap', '待定')}%，竞价定价 {len(v.get('auction', {}))} 只，"
                f"筛选 {len(v.get('rounds', {}))} 轮，提醒及复提醒入库 {e['v1']} 条。"
            )
            out.append(
                "\n仅比较沪深主板及创业板首次信号至收盘报价的价格变化，缺收盘价不代填。"
            )
            for k, label in (("original", "原策略"), ("v1", "指令集 V1")):
                r = s["comparison"][k]
                out.append(
                    f"- {label}　首次信号 {r['signals']}，收盘覆盖 {r['closed']}。"
                    + (
                        f"平均 {r['meanPct']}%，中位 {r['medianPct']}%。"
                        if r["closed"]
                        else "样本不足。"
                    )
                )
        out.append(
            "\n按固定阈值复算已观察到的状态。采样可能漏掉瞬时越线，报价变动不代表成交收益，入库不代表终端送达。"
        )
        return "\n".join(out) + "\n"


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def atomic(path, content):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(path)


def persist(folder, market, data, report, trace):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    tape = folder / f"{market}.jsonl"
    complete = True
    if trace:
        if (tape.stat().st_size if tape.exists() else 0) + len(trace) <= LIMIT:
            with tape.open("ab") as f:
                f.write(trace)
        else:
            complete = False
            data = encode({**json.loads(data), "traceTruncated": True})
            report += "\n采样明细已达上限，继续保留汇总、计划和信号核验。\n"
    atomic(folder / f"{market}.md", report)
    # Write the restart checkpoint last, after the report has succeeded.
    atomic(folder / f"{market}.json", data)
    return complete


def recover(root, today):
    pending = {}
    for path in root.glob("????-??-??/??.json"):
        market, day = path.stem, path.parent.name
        if (
            market not in universe.MARKETS
            or path.parent.is_symlink()
            or path.is_symlink()
        ):
            continue
        try:
            s = json.loads(path.read_text(encoding="utf-8"))
            if s.get("schema") != SCHEMA or s["day"] != day or s["market"] != market:
                continue
            age = (today - date.fromisoformat(day)).days
            if s["final"]:
                # Only remove this module's own completed, expired reports.
                if age > 30:
                    for suffix in (".jsonl", ".md", ".json"):
                        path.with_suffix(suffix).unlink(missing_ok=True)
                    if not any(path.parent.iterdir()):
                        path.parent.rmdir()
            else:
                pending[(market, day)] = s
        except (KeyError, ValueError, OSError):
            LOG.exception("cannot read audit checkpoint %s", path.name)
    return pending


class Monitor:
    def __init__(self, app, root):
        self.app, self.root = app, root
        self.books = {}
        self.saved = {}
        self.previous_day = self.last_status = None
        self.errors = {}

    def quotes(self, market, day, rows, now):
        book = self.books.get((market, day))
        if book and market == "CN":
            book.quotes(rows, now)

    async def poll(self, now):
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.previous_day != now.date():
            pending = await asyncio.to_thread(recover, self.root, now.date())
            for (m, day), state in pending.items():
                if (m, day) not in self.books:
                    self.books[m, day] = Audit(session(m, day), state)
            self.previous_day = now.date()
        for m in universe.MARKETS:
            day = str(now.astimezone(feeds.tz(m)).date())
            try:
                w = session(m, day)
                if (
                    w
                    and w.start - 20 * MINUTE <= now < w.final
                    and (m, day) not in self.books
                ):
                    path = self.root / day / f"{m}.json"
                    if path.exists():
                        raise ValueError("unexpected existing audit checkpoint")
                    self.books[m, day] = Audit(w)
                self.errors.pop(m, None)
            except (KeyError, TypeError, ValueError, IndexError, OSError) as exc:
                self.errors[m] = type(exc).__name__
        for key, book in list(self.books.items()):
            m, day = key
            try:
                # Other markets may have yielded for a write. Read the clock
                # again before comparing this market's latest quote to now.
                now = max(now, self.app.now())
                if now < book.w.final:
                    book.sample(self.app, now)
                last = self.saved.get(key)
                if (
                    not last
                    or now >= book.w.final
                    or now - last >= timedelta(seconds=30)
                ):
                    book.reconcile(self.app.db, now)
                    trace = "".join(encode(row) + "\n" for row in book.trace).encode()
                    complete = await asyncio.to_thread(
                        persist,
                        self.root / day,
                        m,
                        encode(book.s),
                        book.report(),
                        trace,
                    )
                    if not complete:
                        book.s["traceTruncated"] = True
                        book.fault("明细已达上限")
                    book.trace.clear()
                    self.saved[key] = now
                    if book.s["final"]:
                        self.books.pop(key)
                        self.saved.pop(key)
                self.errors.pop(f"{day}/{m}", None)
            except Exception as exc:
                if len(book.trace) > 1024:
                    book.trace.clear()
                    book.fault("采样明细未能写盘")
                if f"{day}/{m}" not in self.errors:
                    LOG.exception("cannot audit %s %s", m, day)
                self.errors[f"{day}/{m}"] = type(exc).__name__
        if not self.last_status or (now - self.last_status).total_seconds() >= 8:
            status = {
                "at": now.isoformat(),
                "source": "NAS",
                "build": self.app.CONFIG["version"],
                "markets": {m: b.s["status"] for (m, _), b in self.books.items()},
                "errors": self.errors,
            }
            await asyncio.to_thread(atomic, self.root / "status.json", encode(status))
            self.last_status = now


async def watch(app, root):
    """Run within app.lifespan. Audit I/O failures cannot stop the price loop."""
    monitor = Monitor(app, root)
    app.audit_quotes = monitor.quotes
    try:
        while True:
            try:
                await monitor.poll(app.now())
            except Exception:
                LOG.exception("NAS audit poll failed")
            await asyncio.sleep(2 if monitor.books else 8)
    finally:
        app.audit_quotes = None
