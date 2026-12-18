"""Point-in-time premarket research and immutable model plan inputs."""

from bisect import bisect_left
from datetime import datetime
from statistics import correlation, covariance, pstdev, variance

from config import BF, BOOK, CONFIG, CY, KC, SH, YK
from feeds import factors
from plan import Plan


def returns(prices, cutoff):
    items = sorted({d: float(px) for d, px in prices if d < cutoff and px > 0}.items())
    return {
        d: 100 * (price / items[i - 1][1] - 1)
        for i, (d, price) in enumerate(items)
        if i
    }


def link(src, dst, day, move):
    # Pair only the latest external close strictly before each local trading date.
    x, y = returns(src, day), returns(dst, day)
    dates = list(x)
    pairs = []
    last = None
    for d, v in y.items():
        n = bisect_left(dates, d) - 1
        if (
            n < 0
            or last == dates[n]
            or (datetime.fromisoformat(d) - datetime.fromisoformat(dates[n])).days > 5
        ):
            continue
        last = dates[n]
        pairs.append([last, d, float(x[dates[n]]), float(v)])
    pairs = pairs[-60:]
    r = {"n": len(pairs), "samples": pairs}
    if len(pairs) < 20:
        return r
    a, b = zip(*(p[2:] for p in pairs))
    if pstdev(a) < 1e-9 or pstdev(b) < 1e-9:
        return r
    beta = covariance(a, b) / variance(a)
    return dict(
        **r,
        corr=round(float(correlation(a, b)), 3),
        beta=round(float(beta), 3),
        hit=round(float(sum(i * beta * j > 0 for i, j in zip(a, b)) / len(a) * 100), 1),
        effect=None if move is None else round(float(beta * move), 2),
    )


def branch_frequency(closes):
    sample = [
        closes[i] > sum(closes[i - 20 : i]) / 20
        for i in range(max(20, len(closes) - 60), len(closes))
    ]
    return (
        (round(100 * sum(sample) / len(sample), 1), len(sample))
        if sample
        else (None, 0)
    )


def build(day, stamp, bars, rows, ctx, maps, custom=None, review=None):
    cutoff = datetime.fromisoformat(stamp)
    prev = ctx["days"][-1]
    if prev >= day or datetime.fromisoformat(ctx["stamp"]) > cutoff:
        raise ValueError("数据时间晚于计划")
    world = {
        k: r
        for k, r in ctx["world"].items()
        if datetime.fromisoformat(r["stamp"]) <= cutoff
    }
    series = {k: [[d, px] for d, px in v if d < day] for k, v in ctx["prices"].items()}
    tech = {}
    for k, x in bars.items():
        a = [b for b in x if b[0] <= prev]
        if not a or a[-1][0] != prev or len(a) < 2:
            continue
        series[k] = [[b[0], float(b[2])] for b in a]
        px = series[k][-1][1]
        r = rows.get(k, {})
        t = r.get("stamp")
        valid = (
            t
            and t[:10] == prev
            and t[11:16] >= "15:00"
            and datetime.fromisoformat(t) <= cutoff
        )
        ft = r.get("flowDay")
        f = (
            r.get("flow")
            if ft
            and ft[:10] == prev
            and ft[11:16] >= "15:00"
            and datetime.fromisoformat(ft) <= cutoff
            else None
        )
        change = round((px / float(a[-2][2]) - 1) * 100, 3)
        tech[k] = dict(
            name=BOOK[k][0] if k in BOOK else r.get("name", k),
            px=px,
            change=change,
            pe=r.get("pe") if valid else None,
            turn=r.get("turn") if valid else None,
            flow=f,
            flowDay=ft if f is not None else None,
            flowSource=r.get("flowSource", "东财快照") if f is not None else None,
            stamp=t if valid else prev + "T15:00:00+08:00",
            **factors(a, prev, px),
        )
        for n in [5, 10, 20, 60]:
            tech[k]["m" + str(n)] = (
                round(sum(float(b[2]) for b in a[-n:]) / n, 2) if len(a) >= n else None
            )
    if any(k not in tech for k in [SH, CY, KC, *BOOK]) or any(
        not tech[k]["m20"] for k in (SH, CY, KC)
    ):
        raise ValueError("缺少同日收盘或均线数据，未生成")
    for k in [SH, CY, KC, "sh000300"]:
        if (
            k not in tech
            and k in series
            and len(series[k]) >= 2
            and series[k][-1][0] == prev
        ):
            a = [r[1] for r in series[k]]
            tech[k] = dict(
                name=world.get(k, {}).get("name", k),
                px=a[-1],
                change=round((a[-1] / a[-2] - 1) * 100, 3),
                stamp=prev + "T15:00:00+08:00",
                **{
                    "m" + str(n): round(sum(a[-n:]) / n, 2) if len(a) >= n else None
                    for n in [5, 10, 20, 60]
                },
            )
    rules = CONFIG["risk"]

    # Price levels in a new plan are re-anchored to the prior close.
    def band(k, lo, hi):
        return [round(tech[k]["px"] * rules[name], 2) for name in (lo, hi)]

    stops = {
        k: band(k, "stop", "take")
        if k in [BF, YK]
        else band(k, "lossFactor", "gainFactor")
        for k in BOOK
    }
    p = custom or Plan(
        day=day,
        line=tech[SH]["m20"],
        growth=tech[CY]["m5"],
        star=tech[KC]["m20"],
        recovery=tech[SH]["m5"],
        amount=rules["amount"],
        noon=rules["noon"],
        limit=rules["limit"],
        bf=band(BF, "buyLow", "buyHigh"),
        yak=band(YK, "buyLow", "buyHigh"),
        stops=stops,
    )
    # Descriptive daily close proxy, not intraday branch prediction.
    prob, count = branch_frequency([a[1] for a in series[SH]])
    links = []
    for a, targets in maps.items():
        src = world.get(a, {})
        move = src.get("change") if src.get("stamp", "")[:10] >= prev else None
        for b in targets:
            links.append(
                dict(
                    src=a,
                    dst=b,
                    fromName=src.get("name", a),
                    toName=tech.get(b, world.get(b, {})).get("name", b),
                    move=move,
                    **link(series.get(a, []), series.get(b, []), day, move),
                )
            )
    portfolio, scenarios = positions(tech, p)
    contrib = round(sum(x["contribution"] for x in portfolio), 3)
    bench = {
        k: round(contrib - tech[k]["change"], 3) if k in tech else None
        for k in (SH, "sh000300")
    }
    a50 = world.get("hf_CHA50CFD")
    implied = (
        round(tech[SH]["px"] * a50["px"] / a50["prev"], 2)
        if a50 and a50["stamp"][:10] >= prev
        else None
    )

    def screen(k, r):
        limits = CONFIG["screen"]
        failures = []
        for key, title, check in [
            ("pe", "PE", lambda x: 0 < x <= limits["peMax"]),
            ("rsi", "RSI6", lambda x: x <= limits["rsiMax"]),
            ("gap", "距 MA20", lambda x: limits["gapMin"] <= x <= limits["gapMax"]),
            ("turn", "换手", lambda x: x <= limits["turnMax"]),
            ("flow", "主力流入", lambda x: x > limits["flowMin"]),
        ]:
            if r.get(key) is None:
                failures.append(title + "缺失")
            elif not check(r[key]):
                failures.append(title + "不符")
        return [
            k,
            r["name"],
            r["px"],
            r.get("pe"),
            r.get("rsi"),
            r.get("gap"),
            r.get("turn"),
            r.get("flow"),
            "、".join(failures) or "通过",
        ]

    picks = sorted(
        [
            screen(k, v)
            for k, v in tech.items()
            if k.startswith(("sh", "sz"))
            and k not in [SH, CY, KC, "sz399001", "sh000300"]
        ],
        key=lambda a: (a[-1] != "通过", -(a[-2] or 0)),
    )
    return {
        "day": day,
        "stamp": stamp,
        "prev": prev,
        "world": world,
        "tech": tech,
        "links": links,
        "p": p.model_dump(mode="json"),
        "prob": prob,
        "n": count,
        "mood": ctx["mood"],
        "sectors": ctx.get("sectors", []),
        "calendar": ctx.get("calendar", []),
        "portfolio": portfolio,
        "scenarios": scenarios,
        "implied": implied,
        "contrib": contrib,
        "bench": bench,
        "picks": picks,
        "prior": review,
        "cached": ctx.get("cached", {}),
        "source": ctx["stamp"],
        "config": CONFIG,
        "series": series,
    }


def positions(tech, p):
    portfolio = []
    for k, (name, w, low, *_) in BOOK.items():
        t = tech[k]
        hi = w or (3 if k == BF else 2)
        zone = {BF: p.bf, YK: p.yak}.get(k)
        mid = round(sum(zone) / 2, 4) if zone else t["px"]
        st, goal = p.stops[k]
        rr = round((goal - mid) / (mid - st), 2) if st < mid < goal else None
        portfolio.append(
            {
                "code": k,
                "name": name,
                "base": w,
                "low": low,
                "high": hi,
                "mid": mid,
                "zone": zone,
                "stop": st,
                "goal": goal,
                "rr": rr,
                "contribution": round(w * t["change"] / 100, 4),
            }
        )

    def result(side, key):
        return round(sum(x[side] * (x[key] / x["mid"] - 1) for x in portfolio), 3)

    scenarios = [
        ["破位 · 全部止损", 34, result("low", "stop")],
        [
            "中性 · 新仓达到一半目标",
            48,
            round(
                sum(
                    x["high"] * (x["goal"] / x["mid"] - 1) / 2
                    for x in portfolio
                    if not x["base"]
                ),
                3,
            ),
        ],
        ["守住 · 全部达标", 48, result("high", "goal")],
        ["守住 · 全部止损", 48, result("high", "stop")],
    ]
    return portfolio, scenarios


def revise(record, p, dt):
    data = dict(record)
    data["parent"] = data.pop("id")
    data["p"] = p.model_dump(mode="json")
    data["stamp"] = dt.isoformat()
    data["stage"] = "人工修订"
    data["portfolio"], data["scenarios"] = positions(data["tech"], p)
    return data
