"""A second, isolated observation ledger alongside the 8.4 scanner."""

import asyncio
import json
import logging
import time
from copy import deepcopy
from datetime import datetime

import httpx

import feeds
import sources
import v1
import v1data
from config import SH, SZ

LOG = logging.getLogger(__name__)


def start_day(day, old):
    return {
        "day": day,
        "phase": "等待日历与行情",
        "book": old.get("book", {}),
        "orders": [],
        "alerts": [],
        "latest": {},
        "sent": 0,
        "outbox": [],
        "auction": {},
        "samples": {},
        "rounds": {},
        "ranked": [],
        "checks": {},
        "counts": {},
        "marks": {},
        "pending": old.get("pending", {}),
        "traded": [],
        "rev": old.get("rev", 0),
        "leaders": [],
    }


def breadth(rows, basis, dt, total):
    stocks = [
        r
        for k, r in rows.items()
        if k.startswith(("sh", "sz"))
        and r["stamp"][:10] == basis
        and (r.get("volume") or 0) > 0
        and (r.get("upper") or 0) > 0
        and (r.get("lower") or 0) > 0
        and not r.get("conflict")
    ]
    return {
        "day": basis,
        "at": dt.isoformat(),
        "valid": len(stocks),
        "read": len(rows),
        "total": total,
        "up": sum(r["px"] == r["upper"] for r in stocks),
        "down": sum(r["px"] == r["lower"] for r in stocks),
    }


def pressure(s, dt, r):
    up, down = r["up"], r["down"]
    for n, hit, msg, level in [
        (3, up >= 72, "一致期，停止买入", up // 100),
        (4, up <= 42, "冰点，仅观察低吸", 0),
        (
            5,
            down >= 28,
            "跌停放大，停止买入" if down < 59 else "只减不加",
            int(down >= 59),
        ),
    ]:
        last = s["marks"].get(str(n), -1)
        if hit and level > last:
            v1.notify(s, dt, n, "沪深", msg, level)
        s["marks"][str(n)] = level if hit else -1


def auction(s, dt, q, baseline):
    t = dt.hour * 100 + dt.minute
    if not 915 <= t < 930:
        return
    for k, x in q.items():
        stamp = datetime.fromisoformat(x["stamp"])
        if stamp.date() != dt.date() or not 0 <= (dt - stamp).total_seconds() <= 90:
            continue
        minute = stamp.hour * 100 + stamp.minute
        if minute < 915 or minute >= 930:
            continue
        phase = "可撤" if minute < 920 else "不可撤" if minute < 925 else "定价"
        price = x.get("indicative") if minute < 925 else x.get("open")
        if not price and (k == SH or (x.get("volume") or 0) > 0):
            price = x["px"]
        s["samples"].setdefault(phase, {})[k] = [
            x["stamp"],
            price,
            round(100 * (price / x["prev"] - 1), 4) if price else None,
        ]
        if minute < 925 or k in s["auction"]:
            continue
        price = x.get("open")
        if not price or price <= 0:
            continue
        gap = round((price / x["prev"] - 1) * 100, 5)
        s["auction"][k] = gap
        if gap > (0.8 if k == SH else 3):
            v1.notify(s, dt, 1, k, f"竞价高开 {gap:.2f}%，今日不追")
    if t >= 925 and baseline and "market" not in s:
        s["market"] = r = v1.regime(**baseline)
        s["locked"] = dt.isoformat()
        v1.notify(s, dt, 2, "沪深", f"定档 {r['tier']} · 仓位上限 {r['cap']}%")
        pressure(s, dt, r)
        if r["amount"] < 14824:
            v1.notify(
                s,
                dt,
                6,
                "沪深",
                "缩量，降两档" if r["amount"] < 14000 else "缩量，降一档",
            )


def defer(s, dt, k, hit):
    n, portion, reason = hit
    old = s["pending"].get(k)
    if old and (old["rule"] < n or old["rule"] == n and old["portion"] >= portion):
        return
    s["pending"][k] = {"rule": n, "portion": portion, "reason": reason, "day": s["day"]}
    v1.notify(
        s,
        dt,
        n,
        k,
        f"{reason} · 次日开盘模拟{'清仓' if portion == 1 else '减仓 ' + str(round(100 * portion, 1)) + '%'}",
        int(portion == 1),
        True,
    )


def sell(s, dt, k, q, hit):
    n, fraction, reason = hit
    p = s["book"][k]
    t = dt.hour * 100 + dt.minute
    if (
        t >= 1457
        or n == 17
        and s["pending"].get(k, {}).get("day", s["day"]) == s["day"]
        or p["day"] == s["day"]
        or not q.get("lower")
        or q["px"] <= q["lower"]
        or sum(x["side"] == "卖" for x in s["orders"]) >= 3
    ):
        defer(s, dt, k, hit)
        return
    w = p["weight"] * fraction
    s["orders"].append(
        {
            "time": dt.strftime("%H:%M:%S"),
            "code": k,
            "side": "卖",
            "price": q["px"],
            "weight": w,
            "reason": reason,
            "pnl": round(w * (q["px"] / p["cost"] - 1), 5),
        }
    )
    s["pending"].pop(k, None)
    if fraction >= 1:
        del s["book"][k]
    else:
        p["weight"] -= w
        p["reduced"] = s["day"]
    s["traded"].append(k)
    v1.notify(
        s,
        dt,
        n,
        k,
        f"{reason} · 模拟减仓 {w:.2f} 个百分点，现价 {q['px']}",
        int(fraction == 1),
    )


def buy(s, dt, k, q, a, kind, info):
    book = s["book"]
    p = book.get(k)
    if (
        sum(x["side"] == "买" for x in s["orders"]) >= 2
        or k in s["traded"]
        or k in s["pending"]
    ):
        return
    if p and (
        kind != "加仓"
        or p["added"]
        or p["touchDay"] >= s["day"]
        or q["px"] <= p["cost"]
        or p.get("touches") != 2
        or p.get("lastTouch") != s["day"]
    ):
        return
    price = q["px"]
    line = v1.stop(kind, a, price)
    want = p["initial"] / 2 if p else v1.SIZE[kind]
    w, reason = v1.size(book, k, info, want, price, line, s["cap"])
    if reason:
        s["checks"][k] = reason
        if reason == "风险超限":
            v1.notify(
                s, dt, 18, k, f"原仓位超限，缩至 {w}% " if w else "风险超限，拒绝新增"
            )
    if not w:
        return
    if p:
        cost = (p["weight"] + w) / (p["weight"] / p["cost"] + w / price)
        p.update(
            cost=cost,
            weight=p["weight"] + w,
            added=True,
            stop=max(line, p["stop"]),
            day=s["day"],
        )
    else:
        book[k] = p = dict(
            **info,
            weight=w,
            cost=price,
            day=s["day"],
            kind=kind,
            initial=w,
            added=False,
            stop=line,
            touchDay=s["day"],
            touches=int(kind == "B1"),
            lastTouch=s["day"] if kind == "B1" else "",
        )
    s["orders"].append(
        {
            "time": dt.strftime("%H:%M:%S"),
            "code": k,
            "side": "买",
            "price": price,
            "weight": w,
            "reason": kind,
            "stop": p["stop"],
        }
    )
    s["traded"].append(k)
    v1.notify(
        s,
        dt,
        7 if kind == "加仓" else 6 + int(kind[1]),
        k,
        f"{kind} · 模拟买入 {w}% @ {price} · 保护线 {p['stop']:.2f}",
    )


def evaluate(s, dt, quotes, metrics, flows, pool, days, live):
    t = dt.hour * 100 + dt.minute
    day = s["day"]
    close = t >= 1500
    market = s.get("market")
    if live:
        pressure(s, dt, live)
    s["breadth"] = live
    s["checks"] = {}
    ranked = []
    technical = 0
    for k in pool:
        q = quotes.get(k)
        a = metrics.get(k)
        f = flows.get(k, {})
        hist = [f.get(d) for d in days]
        if not q or not a:
            reason = "缺报价或日线"
        elif "ST" in q["name"].upper() or (q.get("cap") or 0) <= 100:
            reason = "R10–11 市值或 ST"
        elif k not in s["auction"]:
            reason = "缺竞价"
        elif s["auction"][k] > 3:
            reason = "竞价高开"
        elif err := v1.technical(q, a, k in s["leaders"]):
            reason = err
        else:
            technical += 1
            if None in hist:
                reason = "缺前两日资金"
            elif min(hist) <= 0:
                reason = "R23 两日资金"
            elif t < 1000:
                reason = "待 10:00 确认"
            elif f.get("morning") is None:
                reason = "缺 10:00 资金"
            elif f["morning"] <= 0:
                reason = "R23 早盘资金"
            elif not (q.get("floatCap") or 0) > 0:
                reason = "缺流通市值"
            elif not close and (
                not f.get("ts")
                or not 0 <= (dt - datetime.fromisoformat(f["ts"])).total_seconds() <= 90
            ):
                reason = "缺实时资金"
            elif (f.get("close" if close else "now") or 0) <= 0:
                reason = "R23 资金未确认"
            else:
                bp = f["close" if close else "now"] / q["floatCap"] * 10000
                ranked.append(
                    dict(
                        **a,
                        code=k,
                        name=q["name"],
                        px=q["px"],
                        stamp=q["stamp"],
                        bp=bp,
                        history=hist,
                        morning=f["morning"],
                        net=f.get("close" if close else "now"),
                        floatCap=q["floatCap"],
                    )
                )
                reason = "通过"
        s["checks"][k] = reason
    s["ranked"] = v1.rank(ranked)
    s["counts"].update(l3=technical, l4=len(ranked))
    if t < 1015:
        slot = "09:25" if t < 1000 else "10:00"
        if (slot == "10:00" or t < 930) and (
            slot not in s["rounds"]
            or any("缺" in v for v in s["rounds"][slot]["checks"].values())
        ):
            s["rounds"][slot] = {
                "at": dt.isoformat(),
                "checks": dict(s["checks"]),
                "ranked": s["ranked"],
                "counts": dict(s["counts"]),
            }
    cap = market["cap"] if market else 0
    if t >= 1000 and not ranked:
        cap = 0
    if live and live["down"] >= 28:
        cap = min(cap, 0 if live["down"] >= 59 else 10)
    s["cap"] = cap
    reasons = []
    if s["counts"].get("l1") == 0:
        reasons.append("基础数据待补")
    if not market:
        reasons.append("缺 09:25 定档")
    elif market["blocked"]:
        reasons.append("定档禁止开仓")
    if SH not in s["auction"]:
        reasons.append("指数竞价待核")
    elif s["auction"][SH] > 0.8:
        reasons.append("指数高开")
    if not live:
        reasons.append("待盘中涨跌停统计")
    elif live["up"] >= 72 or live["down"] >= 28:
        reasons.append("盘中涨跌停限制")
    if not cap:
        reasons.append("E 档 · 零仓")
    if not v1.window(t):
        reasons.append("买入窗口关闭")
    if not s["ranked"]:
        reasons.append("候选为空")
    s["blocks"] = reasons
    if t < 930 or 1457 <= t < 1500:
        return
    for k, p in list(s["book"].items()):
        q = quotes.get(k)
        a = metrics.get(k)
        if not q:
            continue
        p["last"] = q["px"]
        p["stamp"] = q["stamp"]
        pending = s["pending"].get(k)
        if pending and pending["day"] < day and t < 1045:
            sell(s, dt, k, q, (pending["rule"], pending["portion"], pending["reason"]))
            continue
        if not a:
            continue
        if p["kind"] in ("B1", "B2"):
            p["stop"] = v1.stop(p["kind"], a, p["cost"])
        p["minuteReady"] = a.get("red60") is not None and a.get("div15") is not None
        if (
            p["lastTouch"] != day
            and a["ma5"] * 0.99 <= q["px"] <= a["ma5"] * 1.005
            and a["rise5"]
        ):
            p["touches"] += 1
            p["lastTouch"] = day
        series = p.setdefault("prices", {})
        minute = dt.hour * 60 + dt.minute
        series[str(minute)] = q["px"]
        base = series.get(str(minute - 5))
        late = 1440 <= t < 1457 and base and q["px"] > base * 1.02 and q["change"] < 3
        f = flows.get(k, {})
        reverse = (f.get("close") or 0) < 0 and (f.get(days[0], 0) or 0) > 0
        hit = v1.exit_rule(p, q, a, close, reverse, late)
        if hit and (p.get("reduced") != day or close and hit[0] < 16):
            sell(s, dt, k, q, hit)
        if close:
            p["prices"] = {}
    if market and 930 <= t < 1045:
        # Never liquidate holdings just because a feed is incomplete.
        target = (
            market["cap"]
            if t < 1015
            or any("缺" in x for x in s["checks"].values())
            or s["counts"].get("missing")
            else cap
        )
        for k in sorted(s["book"], key=lambda k: -s["book"][k]["weight"]):
            excess = sum(p["weight"] for p in s["book"].values()) - target
            if excess <= 0:
                break
            if k not in quotes or k in s["traded"] or k in s["pending"]:
                continue
            portion = next(
                f
                for f in (1 / 3, 0.5, 1)
                if f * s["book"][k]["weight"] >= excess or f == 1
            )
            sell(s, dt, k, quotes[k], (2, portion, "超出定档仓位"))
    if reasons:
        return
    for r in s["ranked"][:2]:
        k = r["code"]
        if kind := v1.entry(quotes[k], metrics[k], t, live["up"] <= 42, k in s["book"]):
            buy(
                s,
                dt,
                k,
                quotes[k],
                metrics[k],
                kind,
                dict(**pool[k], leader=k in s["leaders"]),
            )


class Engine:
    def __init__(self, app):
        self.app = app
        self.s = app.get("v1state", {})
        self.facts = app.get("v1facts", {})
        self.market = app.get("v1base", {})
        self.rows = {}
        self.live = None
        self.estimate = None
        self.days = []
        self.phase = "等待全市场报价"
        self.failures = {}
        self.rev = self.s.get("rev", 0)
        self.bars = {}
        self.flows = {}
        self.minute = {}
        self.retry = 0

    def observe(self, rows, basis, now, total, *, paused=False):
        self.rows = rows
        if paused:
            # Morning quotes can warm the daily inputs, not the live breadth.
            return
        self.live = breadth(rows, basis, now, total)
        if now.hour == 9 and 20 <= now.minute < 25:
            # Auction estimates are for display only. Never treat prior closes as matched prints.
            matched = []
            for k, r in rows.items():
                if not k.startswith(("sh", "sz")) or r.get("conflict"):
                    continue
                stamp = datetime.fromisoformat(r["stamp"])
                if (
                    stamp.hour != 9
                    or not 20 <= stamp.minute < 25
                    or not 0 <= (now - stamp).total_seconds() <= 90
                ):
                    continue
                price = r.get("indicative")
                if price and 0 < (r.get("lower") or 0) <= price <= (
                    r.get("upper") or 0
                ):
                    matched.append(price == r["upper"])
            self.estimate = (
                {
                    "day": str(now.date()),
                    "at": now.isoformat(),
                    "valid": len(matched),
                    "total": total,
                    "up": sum(matched),
                }
                if matched
                else None
            )
        if basis == str(now.date()) and now.hour >= 15:
            self.app.put("v1close", self.live)

    def save(self, s):
        events = s.pop("outbox")
        s["outbox"] = []
        self.rev += 1
        s["rev"] = self.rev
        with self.app.db:
            self.app.db.execute(
                "insert or replace into settings values ('v1state',?)",
                (json.dumps(s, ensure_ascii=False, allow_nan=False),),
            )
            self.app.db.executemany(
                "insert or ignore into alerts(day,k,stamp,msg) values(?,?,?,?)", events
            )
        self.s = s

    def view(self):
        s = self.s
        return dict(
            {
                k: v
                for k, v in s.items()
                if k not in ("latest", "outbox", "marks", "book")
            },
            rev=self.rev,
            progress=" · ".join([self.phase, *self.failures.values()]),
            baseline=self.market,
            previous={
                k: [self.flows.get(k, {}).get(d) for d in self.days]
                for k in self.facts.get("pool", {})
            }
            if self.facts.get("day") == s.get("day")
            else {},
            book={
                k: {f: v for f, v in p.items() if f != "prices"}
                for k, p in s.get("book", {}).items()
            },
            pool=self.facts.get("pool", {})
            if self.facts.get("day") == s.get("day")
            else {},
        )

    def acknowledge(self, day, i):
        s = deepcopy(self.s)
        if s.get("day") != day or not 0 <= i < len(s["alerts"]):
            return False
        s["alerts"][i]["ack"] = True
        self.save(s)
        return True

    def status(self, msg):
        self.phase = msg
        self.rev += 1

    async def prepare(self, c, day, days):
        # Use only the last complete session. Opening prints never replace yesterday's turnover.
        prior = days[0]
        if self.market.get("day") != day:
            b = (
                self.live
                if self.live and self.live["day"] == prior
                else self.app.get("v1close", {})
            )
            if b.get("day") == prior and b["valid"] >= 0.9 * b["total"]:
                index = await sources.pull(c, "qq", [SH, SZ])
                if (
                    SH in index
                    and SZ in index
                    and all(
                        index[k]["stamp"][:10] == prior
                        and index[k]["stamp"][11:16] >= "15:00"
                        for k in (SH, SZ)
                    )
                ):
                    bars = await feeds.daily(c, index[SH])
                    if len(bars) >= 20 and bars[-1][0] == prior:
                        amt = sum(index[k]["amount"] for k in (SH, SZ)) / 10000
                        if amt > 0:
                            self.market = {
                                "day": day,
                                "basis": prior,
                                "coverage": b["valid"],
                                "inputs": {
                                    "up": b["up"],
                                    "down": b["down"],
                                    "amount": round(amt, 2),
                                    "sh": index[SH]["px"],
                                    "ma": sum(float(x[2]) for x in bars[-20:]) / 20,
                                },
                            }
                            self.app.put("v1base", self.market)
        if self.facts.get("day") != day or self.facts.get("retry", False):
            f = await v1data.fundamentals(c, day, self.rows, self.status)
            counts = f["counts"]
            f["retry"] = counts["l1"] == 0 or counts["missing"] > counts["cap"] * 0.05
            if (
                self.facts.get("day") != day
                or counts["missing"] <= self.facts["counts"]["missing"]
            ):
                self.facts = f
                self.app.put("v1facts", f)
            self.retry = time.monotonic() + 300
        if self.s.get("day") == day and not self.s.get("at"):
            self.save(dict(self.s, counts=self.facts["counts"], phase="等待集合竞价"))
        self.status("日线与主力资金核验")
        keys = set(self.facts["pool"]) | set(self.s.get("book", {}))

        async def one(k):
            bars = await feeds.daily(
                c, {"code": k, "ticker": k[2:], "market": "CN", "stamp": prior}
            )
            bars = [x for x in bars if x[0] < day]
            if len(bars) >= 60 and bars[-1][0] == prior:
                self.bars[k] = bars

        for g in v1data.groups(keys - self.bars.keys(), 4):
            await asyncio.gather(*(one(k) for k in g))
        self.status(
            f"盘前已核验 · 日线 {len(self.bars)}/{len(keys)}"
            + (" · 等待前收数据" if self.market.get("day") != day else "")
        )

    async def enrich(self, c, dt, days):
        self.days = days
        keys = set(self.facts.get("pool", {})) | set(self.s.get("book", {}))

        async def enrich_one(k):
            f = await v1data.flow(c, k, days, dt)
            self.flows.setdefault(k, {}).update(
                {key: value for key, value in f.items() if value is not None}
            )
            if k in self.s.get("book", {}) and (
                k not in self.minute or (dt.timestamp() - self.minute[k]["at"]) >= 150
            ):
                m = {"at": dt.timestamp()}
                for scale in (15, 60):
                    try:
                        bars = await v1data.minutes(c, k, dt, scale)
                        if bars:
                            if scale == 60:
                                m["red60"] = v1.streak(v1.macd(bars))
                            else:
                                m["div15"] = v1.divergence(bars)
                    except v1data.BAD_DATA:
                        LOG.warning("V1 %s minute feed missing %s", scale, k)
                self.minute[k] = m

        for g in v1data.groups(keys, 4):
            await asyncio.gather(*(enrich_one(k) for k in g))
        self.rev += 1

    async def step(self, c, day, days):
        keys = (
            set(self.facts.get("pool", {})) if self.facts.get("day") == day else set()
        ) | set(self.s["book"])
        codes = [SH, *sorted(keys)]
        try:
            quotes = await sources.pull(c, "qq", codes)
        except (TimeoutError, httpx.TimeoutException):
            # Re-read the clock below. A retry must never reuse the original
            # decision time across a buy cutoff or the close.
            quotes = await sources.pull(c, "qq", codes, budget=5)
        dt = self.app.now()
        if day != str(dt.date()):
            return
        t = self.app.hhmm(dt)
        s = deepcopy(self.s)
        s.update(
            at=dt.isoformat(),
            counts=dict(self.facts.get("counts", {}))
            if self.facts.get("day") == day
            else {},
        )
        baseline = self.market.get("inputs") if self.market.get("day") == day else None
        if self.estimate and self.estimate["day"] == day:
            s["estimate"] = self.estimate
        auction(s, dt, quotes, baseline)
        if t < 925:
            s["phase"] = "竞价记录 · 不交易"
        else:
            q = {}
            metrics = {}
            for k in keys:
                x = quotes.get(k)
                if (
                    not x
                    or k not in self.bars
                    or x["stamp"][:10] != day
                    or x.get("conflict")
                ):
                    continue
                stamp = datetime.fromisoformat(x["stamp"])
                if (
                    stamp > dt
                    or not (x.get("upper") or 0) > 0
                    or not (x.get("lower") or 0) > 0
                ):
                    continue
                if t < 930:
                    if k not in s["auction"] or stamp.hour * 100 + stamp.minute < 925:
                        continue
                    x = dict(x, lo=x["px"], hi=x["px"])
                elif t >= 1500:
                    if x["stamp"][11:16] < "15:00" or not (x["volume"] or 0) > 0:
                        continue
                elif not self.app.recent(x, dt):
                    continue
                if x["stamp"] < s.get("seen", {}).get(k, ""):
                    continue
                s.setdefault("seen", {})[k] = x["stamp"]
                q[k] = x
                try:
                    metrics[k] = v1.indicators(self.bars[k], x)
                    m = self.minute.get(k, {})
                    if dt.timestamp() - m.get("at", 0) < 300:
                        metrics[k].update(m)
                except (TypeError, ValueError, IndexError):
                    LOG.warning("V1 invalid bars %s", k)
            live = self.live
            if (
                not live
                or live["day"] != day
                or live["valid"] < live["total"] * 0.9
                or (dt - datetime.fromisoformat(live["at"])).total_seconds() > 410
            ):
                live = None
            s["phase"] = (
                "竞价定档"
                if t < 930
                else "早盘复核"
                if t < 1045
                else "收盘汇总"
                if t >= 1500
                else "盘中监测"
            )
            evaluate(
                s,
                dt,
                q,
                metrics,
                self.flows,
                self.facts.get("pool", {}) if self.facts.get("day") == day else {},
                days,
                live,
            )
            s["inputs"] = {
                k: {
                    "quote": q.get(k),
                    "flow": dict(self.flows.get(k, {})),
                    "technical": metrics.get(k),
                }
                for k in sorted(keys)
            }
        v1.remind(s, dt)
        self.save(s)

    async def loop(self, c):
        jobs = {}
        last = {}
        try:
            while True:
                try:
                    stage = "监测"
                    dt = self.app.now()
                    day = str(dt.date())
                    t = self.app.hhmm(dt)
                    cal = feeds.calendar("CN")
                    if not cal.is_session(day) or t < 400 or t > 1515:
                        await asyncio.sleep(30)
                        continue
                    prior = cal.previous_session(day)
                    days = [str(prior.date()), str(cal.previous_session(prior).date())]
                    if self.s.get("day") != day:
                        if self.s:
                            self.app.put("v1archive-" + self.s["day"], self.s)
                        self.save(start_day(day, self.s))
                        self.bars.clear()
                        self.minute.clear()
                        self.flows.clear()
                        last.clear()
                        self.failures.clear()
                    for name, job in list(jobs.items()):
                        if job.done():
                            del jobs[name]
                            label = {"prepare": "资料", "flow": "资金"}[name]
                            # A failed background fetch must not skip price checks.
                            try:
                                job.result()
                            except Exception as e:
                                LOG.exception("V1 %s", name)
                                self.failures[label] = f"{label}待补采 · {type(e).__name__}"
                            else:
                                self.failures.pop(label, None)
                            self.rev += 1
                    if (
                        920 <= t < 925
                        and time.monotonic() - last.get("auction", -1e9) >= 90
                        and self.app.scanner.request("CN")
                    ):
                        last["auction"] = time.monotonic()
                    current = self.facts.get("day") == day
                    if (
                        current
                        and self.s.get("counts", {}).get("l2")
                        != self.facts["counts"]["l2"]
                    ):
                        self.save(
                            dict(
                                self.s,
                                counts=self.facts["counts"],
                                phase="等待集合竞价",
                            )
                        )
                    need = (
                        not current
                        or self.market.get("day") != day
                        or (
                            current
                            and (
                                self.facts.get("retry")
                                or not self.facts["pool"].keys() <= self.bars.keys()
                                or not self.s["book"].keys() <= self.bars.keys()
                            )
                        )
                    )
                    if (
                        self.rows
                        and need
                        and "prepare" not in jobs
                        and time.monotonic() > self.retry
                    ):
                        self.retry = time.monotonic() + 60
                        jobs["prepare"] = asyncio.create_task(
                            self.prepare(c, day, days)
                        )
                    if (
                        current
                        and "flow" not in jobs
                        and time.monotonic() - last.get("flow", -1e9)
                        > (30 if 930 <= t <= 1130 or 1300 <= t <= 1505 else 1200)
                    ):
                        jobs["flow"] = asyncio.create_task(self.enrich(c, dt, days))
                        last["flow"] = time.monotonic()
                    if (915 <= t <= 1130 or 1300 <= t <= 1515) and (current or t < 930):
                        stage = "行情"
                        await self.step(c, day, days)
                        self.failures.pop(stage, None)
                    if self.failures.pop("监测", None):
                        self.rev += 1
                except Exception as e:
                    LOG.exception("V1 evaluation")
                    self.failures[stage] = f"{stage}待补采 · {type(e).__name__}"
                    self.rev += 1
                await asyncio.sleep(4 if 915 <= t < 1505 else 15)
        finally:
            for job in jobs.values():
                job.cancel()
            await asyncio.gather(*jobs.values(), return_exceptions=True)
