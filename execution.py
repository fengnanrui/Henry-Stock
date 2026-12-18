"""Paper matching, fee calculation and session-level attribution."""

from collections import defaultdict

from config import BF, BOOK, CONFIG, KC, SH, YK
from feeds import active, market


def phase(t):
    for end, label in [
        (915, "盘前整理"),
        (925, "集合竞价 · 只记录"),
        (930, "竞价预判 · 禁止成交"),
        (945, "观察硬锁"),
        (1015, "连续确认"),
        (1045, "破位执行"),
        (1130, "首笔窗口"),
        (1300, "午休"),
        (1345, "补仓窗口"),
        (1430, "辅助窗口"),
        (1450, "定仓"),
        (1500, "记录 · 禁止成交"),
        (1505, "等待收盘核验"),
    ]:
        if t < end:
            return label
    return "收盘复盘"


def match(k, n, r, dt, a, strict=True):
    m = market(k)
    buy = n > 0
    cfg = CONFIG["paper"]
    px = r["px"]
    pos = a["pos"].get(k, {"qty": 0, "today": 0, "cost": 0})
    if not n:
        raise ValueError("数量为零")
    if not active(m, dt):
        raise ValueError("交易所休市，不能模拟成交")
    if not r.get("volume"):
        raise ValueError("停牌或缺成交量")
    if m == "CN":
        t = dt.hour * 100 + dt.minute
        if not (945 <= t < 1130 or 1300 <= t < 1450) or (buy and t >= 1430):
            raise ValueError("集合竞价、观察或定仓锁定期")
        if buy and n % 100:
            raise ValueError("A 股按 100 股整倍数模拟买入")
        if not r.get("upper") or not r.get("lower"):
            raise ValueError("缺涨跌停价")
        if (buy and px >= r["upper"]) or (not buy and px <= r["lower"]):
            raise ValueError("涨跌停限制，未成交")
    if n < 0 and -n > pos["qty"] - (pos["today"] if m == "CN" else 0):
        raise ValueError("可卖不足，检查 T+1")
    limit = cfg["clip"] if m == "CN" else 1000000
    qty = min(abs(n), limit) * (1 if buy else -1)
    slip = (
        next(rate for size, rate in cfg["slip"] if size >= abs(qty) * px)
        if m == "CN"
        else 0
    )
    price = round(px * (1 + (slip if buy else -slip) / 10000), 3 if m == "HK" else 2)
    if m == "CN":
        price = min(max(price, r["lower"]), r["upper"])
    value = abs(qty) * price
    fees = (
        round(
            max(cfg["minimum"], value * cfg["commission"])
            + value * (cfg["transfer"] + (0 if buy else cfg["tax"])),
            2,
        )
        if m == "CN"
        else 0
    )
    if buy and value + fees > a["cash"][m]:
        raise ValueError("模拟资金不足")
    if (
        buy
        and m == "CN"
        and strict
        and (pos["qty"] + n) * price > cfg["cash"][m] * CONFIG["cap"] / 100
    ):
        raise ValueError("超过初始资金 12% 单票上限")
    return {
        "code": k,
        "requested": n,
        "qty": qty,
        "px": price,
        "fee": fees,
        "reference": px,
        "source": r["stamp"],
        "stamp": dt.isoformat(),
        "pnl": None if buy else round((price - pos["cost"]) * abs(qty) - fees, 2),
    }


def ledger(fills, day):
    cash = CONFIG["paper"]["cash"].copy()
    pos = {}
    for f in fills:
        k, n, p, fee = f["code"], f["qty"], f["px"], f["fee"]
        m = market(k)
        cash[m] = round(cash[m] - n * p - fee, 4)
        x = pos.setdefault(k, {"cost": 0, "qty": 0, "today": 0})
        if n > 0:
            x["cost"] = (x["cost"] * x["qty"] + p * n + fee) / (x["qty"] + n)
            if f["stamp"][:10] == day:
                x["today"] += n
        x["qty"] += n
    return {"pos": pos, "cash": cash}


def instruction(k, n, s):
    if k == BF and n > 0:
        return next(
            (
                w["key"]
                for w in s["windows"]
                if w["key"] in ("first", "second") and w["status"] == "已触发"
            ),
            None,
        )
    if k == YK and n > 0 and "yak" in s["events"]:
        return "yak"
    if n < 0 and (k + "止损" in s["events"] or k + "目标" in s["events"]):
        return "risk"
    if n < 0 and k in BOOK and BOOK[k][1] > BOOK[k][2] and "reduce" in s["events"]:
        return "reduce"
    return None


def jobs(state, rows, account, dt, completed):
    # Size each leg by remaining model allocation. Never invent the example holdings.
    capital = CONFIG["paper"]["cash"]["CN"]
    plan = []
    keys = state["events"]
    for k in BOOK:
        r = rows.get(k)
        if not r:
            continue
        pos = account["pos"].get(k, {"qty": 0, "today": 0})
        can = pos["qty"] - pos["today"]
        if can and any(k + kind in keys for kind in ("止损", "目标")):
            plan.append((0, k, -can, "risk"))
        elif can and "reduce" in keys and BOOK[k][1] > BOOK[k][2]:
            tranche = min(2, (dt.minute - 15) // 10)
            target = int(capital * BOOK[k][2] / 100 / r["px"] / 100) * 100
            remain = max(0, can - target)
            if remain:
                n = min(remain, max(100, round(remain / (3 - tranche) / 100) * 100))
                plan.append((1, k, -n, "reduce" + str(tranche)))
    for key, k, weight in [("first", BF, 1.5), ("second", BF, 3), ("yak", YK, 2)]:
        if key not in keys or k not in rows:
            continue
        have = account["pos"].get(k, {}).get("qty", 0)
        qty = int(capital * weight / 100 / rows[k]["px"] / 100) * 100 - have
        plan.append((2, k, max(0, qty), key))
    return [
        x for x in sorted(plan, key=lambda x: x[0]) if (x[1], x[3]) not in completed
    ]


def reconcile(day, all_fills, closing, alerts, branch, previous, scenarios=None):
    # Reconstruct cash flows from actual simulated fills, not target weights.
    fills = [f for f in all_fills if f["stamp"][:10] == day]
    old = ledger([f for f in all_fills if f["stamp"][:10] < day], day)
    names = {k for k, v in old["pos"].items() if v["qty"] and market(k) == "CN"} | {
        f["code"] for f in fills if market(f["code"]) == "CN"
    }
    base = old["cash"]["CN"]
    attr = []
    industries = defaultdict(float)
    missing = []
    for k in sorted(names):
        r = closing.get(k, {})
        if (
            not r.get("prev")
            or not r.get("px")
            or r["stamp"][:10] != day
            or r["stamp"][11:16] < "15:00"
        ):
            missing.append(k)
            continue
        n = old["pos"].get(k, {}).get("qty", 0)
        base += n * r["prev"]
        hold = n * (r["px"] - r["prev"])
        timing = sum(
            f["qty"] * (r["px"] - f["px"]) - f["fee"] for f in fills if f["code"] == k
        )
        sector = CONFIG["industry"].get(k, "其他")
        industries[sector] += hold + timing
        attr.append(
            [k, sector, round(hold, 2), round(timing, 2), round(hold + timing, 2)]
        )
    pnl = round(sum(x[-1] for x in attr), 2) if not missing else None
    ret = round(pnl / base * 100, 4) if pnl is not None and base > 0 else None
    nav = None if pnl is None else round(base + pnl, 2)
    excess = {}
    for k in [SH, "sh000300", KC]:
        r = closing.get(k, {})
        excess[k] = (
            round(ret - r["change"], 3)
            if ret is not None
            and r.get("stamp", "")[:10] == day
            and r["stamp"][11:16] >= "15:00"
            else None
        )
    done = {f.get("rule") for f in fills}
    bad = [f for f in fills if f.get("rule") == "override"]
    expected = [k for k in ("first", "second", "yak", "reduce") if k in alerts]
    checks = [
        [k, "有成交" if any((v or "").startswith(k) for v in done) else "有信号未成交"]
        for k in expected
    ]
    positive = [
        f for f in fills if f.get("rule") not in ("override", "manual", "legacy")
    ]
    good = (
        "按条件完成 " + positive[0]["code"]
        if positive
        else "无已确认的合规成交，暂不评价"
    )
    error = "偏离条件 " + bad[0]["code"] if bad else "无可核实的违规成交"
    return {
        "day": day,
        "nav": nav,
        "pnl": pnl,
        "ret": ret,
        "excess": excess,
        "attr": attr,
        "industries": {k: round(v, 2) for k, v in industries.items()},
        "fills": fills,
        "missing": missing,
        "checks": checks,
        "good": day + " · " + good,
        "error": day + " · " + error,
        "branch": branch,
        "scenarios": [
            [s[0], s[2], round(ret - s[2], 3) if ret is not None else None]
            for s in scenarios or []
        ],
        "violations": len(bad),
    }


def stats(reviews, fills):
    curve = [[r["day"], r["nav"]] for r in reviews if r["nav"] is not None]
    peak = CONFIG["paper"]["cash"]["CN"]
    dd = 0
    for _, v in curve:
        peak = max(v, peak)
        dd = min(dd, 100 * (v / peak - 1))
    sales = [
        f["pnl"]
        for f in fills
        if f.get("pnl") is not None and market(f["code"]) == "CN"
    ]
    wins = [v for v in sales if v > 0]
    losses = [-v for v in sales if v < 0]
    return {
        "curve": curve,
        "drawdown": round(dd, 3) if curve else None,
        "win": round(100 * len(wins) / len(sales), 2) if sales else None,
        "ratio": round(sum(wins) / len(wins) / (sum(losses) / len(losses)), 2)
        if wins and losses
        else None,
    }
