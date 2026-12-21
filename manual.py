"""Handbook v2. Price conditions use percentage points, flows use CNY 100m."""

import math
from datetime import datetime
from decimal import Decimal
from statistics import mean

from pulse import code
from strategy import features

STEPS = [
    (0, 815, "隔夜准备"),
    (815, 915, "盘前校对"),
    (915, 925, "竞价记录"),
    (925, 930, "日型定档"),
    (930, 945, "观察开盘"),
    (945, 1015, "连续 15 分钟确认"),
    (1015, 1045, "先行减仓"),
    (1045, 1130, "首笔买入"),
    (1130, 1300, "午间核对"),
    (1300, 1345, "补足主仓"),
    (1345, 1430, "回踩复核"),
    (1430, 1450, "尾盘微调"),
    (1450, 1500, "收盘记录"),
    (1500, 2400, "收盘复盘"),
]
FILTERS = [
    "涨幅 >5%",
    "主力净流入 >0",
    "涨幅 <9%",
    "RSI6 <70",
    "价格高于 MA20",
    "换手 <20%",
    "非 ST · 市值 ≥100 亿 · 盈利",
]


def when(dt):
    t = dt.hour * 100 + dt.minute
    return next(label for a, b, label in STEPS if a <= t < b)


def fresh(r, dt):
    return bool(
        r
        and r.get("volume")
        and not r.get("closeOnly")
        and not r.get("conflict")
        and -2 <= (dt - datetime.fromisoformat(r["stamp"])).total_seconds() <= 30
    )


def days(q, margin, ratio):
    if margin is not None and margin < 0 or ratio is not None and ratio < 0.5:
        return "防守日"
    if any(x is None for x in q[:5]) or not q[0] or not q[3]:
        return "观望日"
    if all(q):
        return "进攻日"
    if q[4] and (not q[1] or not q[2]):
        return "换结构日"
    return "观望日"


def evaluate(market, day, prior, line, base, candidates, qualified, dt):
    world = market.get("world", {})
    us = [world.get(k, {}) for k in ("gb_sox", "gb_$ixic", "gb_$dji")]

    def timely(x, seconds):
        if not x:
            return False
        age = (
            dt.replace(tzinfo=None) - datetime.fromisoformat(x["stamp"])
        ).total_seconds()
        return -5 <= age <= seconds

    good = (
        all(timely(x, 18 * 3600) for x in us)
        and len({x.get("stamp", "")[:10] for x in us}) == 1
    )
    nums = [x.get("change") for x in us]
    spread = round(max(nums) - min(nums), 3) if good else None
    a50 = world.get("hf_CHA50CFD")
    estimate = (
        round(base * (1 + a50["change"] / 100), 2)
        if base and timely(a50, 6 * 3600)
        else None
    )
    gap = round(100 * (estimate / line - 1), 3) if estimate and line else None
    b = market.get("breadth", {})
    usable = b.get("day") in {day, prior}
    ratio = (
        b["up"] / b["down"]
        if usable and b["down"]
        else (999 if usable and b["up"] else None)
    )
    q = [
        nums[0] * nums[1] > 0 and spread < 1.5 if good else None,
        gap >= 1.5 if gap is not None else None,
        ratio > 1 and b["rise"] > b["fall"] if ratio is not None else None,
        qualified,
        len(candidates) >= 2,
        any(x["rr"] >= 3 for x in candidates),
    ]
    return dict(
        answers=q,
        daytype=days(q, gap, ratio),
        external=nums,
        spread=spread,
        anchor=estimate,
        gap=gap,
        ratio=None if ratio == 999 else ratio,
    )


def screen(k, r, history, day, extra, sector, flow):
    px = r.get("px")
    hist = [x for x in history if x[0] < day]
    f = features(hist, day, px) if px and hist else {}
    change = r.get("change")
    turn = r.get("turn")
    cap = r.get("cap")
    pe = r.get("pe")
    test = [
        change > 5 if change is not None else None,
        flow > 0 if flow is not None else None,
        change < 9 if change is not None else None,
        f["rsi"] < 70 if "rsi" in f else None,
        px > f["ma"] if "ma" in f else None,
        turn < 20 if turn is not None else None,
        code(k)
        and "ST" not in r.get("name", "").upper()
        and "退" not in r.get("name", "")
        and cap >= 100
        and pe > 0
        if cap and pe is not None
        else None,
    ]
    ma = f.get("ma")
    stop = extra.get("stop") or (round(min(px * 0.95, ma * 0.99), 2) if ma else None)
    target = extra.get("goal") or (
        round(max(float(x[3]) for x in hist[-60:]), 2) if len(hist) >= 20 else None
    )
    entry = extra.get("entry") or px
    rr = (
        round((target - entry) / (entry - stop), 3)
        if stop and target and stop < entry < target
        else 0
    )
    return dict(
        code=k,
        name=r.get("name", k),
        px=px,
        change=change,
        ma=ma,
        rsi=f.get("rsi"),
        flow=flow,
        turn=turn,
        cap=cap,
        pe=pe,
        tests=test,
        passed=all(test),
        intensity=round(flow / cap * 100, 4) if cap and flow is not None else None,
        stop=stop,
        goal=target,
        entry=entry,
        rr=rr,
        sector=sector,
        imported=bool(extra),
        ma60=f.get("ma60"),
    )


def trigger(r, x, h, flow, t):
    p = r["px"]
    ma = x["ma"]
    if x["imported"] and p > x["entry"]:
        return
    if (
        ma
        and r.get("lo")
        and r.get("open")
        and r["lo"] <= ma
        and p >= ma
        and p > r["open"]
    ):
        return "A 回踩止跌"
    if t >= 1345:
        return
    if len(h) >= 61:
        y = h[-1]
        prior = max(float(z[3]) for z in h[-61:-1])
        if (
            float(y[2]) > prior
            and float(y[5]) > mean(float(z[5]) for z in h[-6:-1]) * 1.15
            and p >= prior
            and (r.get("lo") or 0) >= prior
        ):
            return "B 突破确认"
        if (
            float(y[2]) < float(y[1]) * 0.96
            and float(y[5]) > mean(float(z[5]) for z in h[-6:-1]) * 1.15
            and (r.get("lo") or 0) >= float(y[4])
            and p > float(y[2])
            and 0 < (r.get("volume") or 0) < float(y[5])
            and str(y[-1]) != "sina_raw"
        ):
            return "C 缩量企稳"
    if flow is not None and flow >= 3 and 3 <= r["change"] < 9:
        return "D 资金确认"


def sell_reason(r, stop, goal, flow, held, cost, lost, broken):
    px = r["px"]
    if px <= stop:
        return "止损 · 价格破位"
    if flow is not None and flow < 0 or lost:
        return "止损 · 资金或主线失效"
    if broken:
        return "减仓 · 指数破位"
    if goal and px >= goal:
        return "止盈 · 到达目标"
    if (
        r.get("hi")
        and r.get("open")
        and (
            r["hi"] - max(px, r["open"]) > max(abs(px - r["open"]) * 2, px * 0.015)
            or r.get("upper")
            and r["hi"] >= r["upper"] > px
        )
    ):
        return "止盈 · 冲高回落"
    if held >= 5 and px < cost * 1.03:
        return "退出 · 五日涨幅不足 3%"


def sizing(px, stop, grade, exposure, sector, used, total, held=0):
    if not 0 < stop < px:
        return 0
    loss = (px - stop) / px
    return max(
        0,
        math.floor(
            1000
            * min(
                (12 if grade == "S" else 4) - held,
                25 - sector,
                total - exposure,
                1 / loss - held,
                (2 - used) / loss,
            )
        )
        / 1000,
    )


def stock_risk(positions, rows):
    value = 0
    weights = {}
    for k, p in positions.items():
        px = rows.get(k, {}).get("px") or p["cost"]
        value += p["qty"] * px
        weights[k] = p["qty"] * px
    return value, weights


def levels(payload):
    if not isinstance(payload, list) or len(payload) > 24:
        raise ValueError("一次最多 24 只")
    out = {}
    for row in payload:
        if not isinstance(row, dict) or not code(row.get("code")):
            raise ValueError("仅支持沪深 A 股代码")
        k = row["code"]
        if k in out:
            raise ValueError("存在重复股票")
        try:
            s, p, g = (float(row[x]) for x in ("stop", "entry", "goal"))
        except (KeyError, ValueError, TypeError):
            raise ValueError("请补全止损、买入和目标")
        if not 0 < s < p < g <= 100000:
            raise ValueError("必须满足 0 < 止损 < 买入 < 目标")
        out[k] = dict(stop=s, entry=p, goal=g)
    return out


def moving(old, px, cost):
    price, basis = Decimal(str(px)), Decimal(str(cost))
    if price >= basis * Decimal("1.15"):
        return max(old, float(basis * Decimal("1.05")))
    return max(old, cost) if price >= basis * Decimal("1.10") else old


def relative(day, history):
    a = [z for z in history if z[0] < day]
    return (round(mean(float(x[2]) for x in a[-20:]), 2) if len(a) >= 20 else None, a)


def lineups(data, base, prior, before, evidence):
    top = list(data.get("pool", {}))[:20]
    result = {}
    lookup = {}
    for key, b in data.get("boards", {}).items():
        members = data.get("members", {}).get(key, [])
        for k in members:
            lookup[k] = key
        share = round(b["amount"] / base * 100, 2) if base else None
        n = sum(k in top for k in members)
        rank = data.get("ranks", {}).get(key, {})
        net = rank.get("net")
        proof = evidence.get(key, {})
        # Public sector totals are not large-order totals. A signed-off
        # observation is necessary when no licensed series is available.
        valid = proof.get("verified") and proof.get("day") == prior
        grade = "C" if net is not None and net < 0 else "B"
        if (
            valid
            and proof["sessions"] >= 2
            and proof["rank"] <= 5
            and (proof["limit"] >= 2 or n >= 3)
            and (share or 0) >= 3
        ):
            if proof["sessions"] >= 3 and proof["limit"] >= 3 and share >= 5:
                grade = "S"
            elif proof["rank"] <= 3 and proof["limit"] >= 2:
                grade = "A"
        result[key] = dict(
            **b,
            **rank,
            key=key,
            share=share,
            top=n,
            grade=grade,
            priorNet=data.get("byday", {}).get(before, {}).get(key, {}).get("net"),
            evidence=proof,
        )
    return result, lookup
