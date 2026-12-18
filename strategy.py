"""Causal daily trend features, independent time splits and next-open execution."""

from datetime import date
from math import isfinite

from config import CONFIG
from feeds import factors

PROFILES = {
    "classic": ("经典", "现价 ≥ MA5 > MA20，距 MA20 不超过 6%，RSI6 为 45–68"),
    "confirm": ("趋势确认", "经典条件 + MA20 高于 MA60，且 MA20 较 5 根前上升"),
    "quiet": ("低波动", "趋势确认 + 前 14 根日线的平均真实波幅不超过前收的 3%"),
}


def features(history, day, px):
    prev = [b for b in history if b[0] < day][-59:]
    values = factors(prev, day, px)
    if len(prev) < 59:
        return values
    c = [float(b[2]) for b in prev]
    tr = [
        max(float(b[3]), p) - min(float(b[4]), p) for p, b in zip(c[-15:-1], prev[-14:])
    ]
    values.update(
        ma60=round((sum(c) + px) / 60, 2),
        prior20=round(sum(c[-24:-4]) / 20, 2),
        atrPct=round(100 * sum(tr) / 14 / c[-1], 2),
    )
    return values


def checks(r, profile):
    cfg = CONFIG["radar"]
    items = []

    def add(label, raw, ok):
        items.append({"label": label, "value": raw, "ok": ok})

    add(
        "现价 ≥ MA5 > MA20",
        f"{r['px']} / {r['ma5']} / {r['ma']}",
        r["px"] >= r["ma5"] > r["ma"],
    )
    add(f"距 MA20 在 0–{cfg['gap']}% 内", r["gap"], 0 <= r["gap"] <= cfg["gap"])
    add(
        f"RSI6 在 {cfg['min']}–{cfg['max']} 之间",
        r["rsi"],
        cfg["min"] <= r["rsi"] <= cfg["max"],
    )
    if profile != "classic":
        for k, label in [("ma60", "MA20 > MA60"), ("prior20", "MA20 高于 5 日前")]:
            add(label, r.get(k), r["ma"] > r[k] if r.get(k) is not None else None)
        if profile == "quiet":
            add(
                "平均真实波幅 / 前收 ≤ 3%",
                r.get("atrPct"),
                r["atrPct"] <= 3 if r.get("atrPct") is not None else None,
            )
    return items


def normalize(raw, before):
    bars = []
    for b in raw:
        if b[0] >= before:
            continue
        day = date.fromisoformat(b[0]).isoformat()
        o, c, h, l, v = map(float, b[1:6])
        if (
            (bars and bars[-1][0] >= day)
            or not all(isfinite(n) and n > 0 for n in (o, c, h, l))
            or not isfinite(v)
            or v < 0
            or h < l
        ):
            raise ValueError("日线顺序或价格异常")
        bars.append((day, o, c, h, l, v))
    return bars


def marks(bars):
    result = []
    for i, b in enumerate(bars):
        r = features(bars[max(0, i - 59) : i], b[0], b[2])
        if i >= 59:
            r["px"] = b[2]
            hit = {k: b[5] > 0 and all(x["ok"] for x in checks(r, k)) for k in PROFILES}
            result.append((hit, b[2] < r["ma"]))
        else:
            result.append(({}, False))
    return result


def simulate(bars, signals, key, start, end, fee):
    # Both strategies start in cash. Open holdings are marked, never sold at a known last close.
    cash = high = 1.0
    shares = cost = entered = 0
    deals = []
    curve = []
    draw = 0
    first = None
    for i in range(start, end):
        day, o, c, _, _, v = bars[i]
        hit, exit_now = signals[i - 1]
        if v > 0:
            if first is None:
                first = o
            if shares and (exit_now or i - entered >= 10):
                cash = shares * o * (1 - fee)
                shares = 0
                deals.append(
                    {
                        "buy": bars[entered][0],
                        "sell": day,
                        "net": round((cash / cost - 1) * 100, 2),
                    }
                )
            elif not shares and hit.get(key):
                cost = cash
                shares = cash / (o * (1 + fee))
                cash = 0
                entered = i
        equity = cash + shares * c
        high = max(high, equity)
        draw = min(draw, equity / high - 1)
        curve.append(round(100 * (equity - 1), 3))
    return {
        "net": round((equity - 1) * 100, 2),
        "draw": round(draw * 100, 2),
        "curve": curve,
        "trades": len(deals),
        "win": round(100 * sum(x["net"] > 0 for x in deals) / len(deals), 1)
        if deals
        else None,
        "holding": bool(shares),
        "deals": deals,
        "benchmark": round(100 * (bars[end - 1][2] / (first * (1 + fee)) - 1), 2)
        if first
        else None,
    }


def study(raw, before, bps):
    bars = normalize(raw, before)
    n = len(bars)
    if n < 100:
        return {"count": n, "needed": 100}
    sig = marks(bars)
    split = n - min(60, (n - 60) // 2)
    result = []
    for key, (title, rule) in PROFILES.items():

        def run(a, b, key=key):
            return simulate(bars, sig, key, a, b, bps / 10000)

        result.append(
            {
                "key": key,
                "title": title,
                "rule": rule,
                "early": run(60, split),
                "late": run(split, n),
            }
        )
    return {
        "count": n,
        "split": bars[split][0],
        "since": bars[60][0],
        "until": bars[-1][0],
        "bps": bps,
        "results": result,
    }
