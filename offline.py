"""Build a network-free single HTML exercise from the same plan and matching engine."""

import json
import math
import random
from datetime import datetime
from pathlib import Path

import research
from config import BF, BOOK, CY, KC, SH, YK
from execution import jobs, ledger, match, reconcile, stats
from feeds import CN, calendar
from plan import Plan, evaluate


def generate():
    rng = random.Random(20261216)
    days = [
        str(d.date())
        for d in calendar("CN").sessions_in_range("2026-06-01", "2026-12-16")
    ][-100:]
    values = {
        SH: 3600,
        CY: 2360,
        KC: 1340,
        "sh000300": 4000,
        **{k: round(v[3] / 5, 2) if k == BF else v[3] for k, v in BOOK.items()},
    }
    names = {
        SH: "上证指数",
        CY: "创业板指",
        KC: "科创 50",
        "sh000300": "沪深 300",
        **{k: v[0] for k, v in BOOK.items()},
    }
    bars = {k: [] for k in values}
    source = []
    rows = {}
    dataset = []
    fills = []
    reviews = []
    moods = []
    times = [m // 60 * 100 + m % 60 for m in [*range(570, 691), *range(780, 901)]]
    for i, d in enumerate(days):
        base = values.copy()
        direction = -1 if i % 4 == 1 else 1
        stamp = d + "T08:15:00+08:00"
        if i >= 80:
            prev = days[i - 1]
            point = {
                "name": "英伟达 · 演示",
                "stamp": prev + "T16:00:00-05:00",
                "beijing": prev + "T16:00:00-05:00",
                "px": source[-1][1],
                "change": round((source[-1][1] / source[-2][1] - 1) * 100, 2),
                "source": "演示数据",
                "phase": "收盘",
            }
            point["beijing"] = (
                datetime.fromisoformat(point["stamp"]).astimezone(CN).isoformat()
            )
            ctx = {
                "world": {"usNVDA": point},
                "prices": {"usNVDA": source[:]},
                "days": days[i - 2 : i],
                "mood": moods[-2:],
                "stamp": stamp,
                "sectors": [["演示设备", rows[BF]["change"], rows[BF]["flow"], prev]],
                "calendar": [[d, "演练", "收盘核对", "演示数据"]],
            }
            r = research.build(d, stamp, bars, rows, ctx, {"usNVDA": [BF, "sz000977"]})
            r.update(demo=True, stage="09:15 前演练")
            p = Plan.model_validate(r["p"])
            hist = {}
            frames = []
            log = []
            seen = set()
            done = set()
            first = False
            for j, t in enumerate(times):
                dt = datetime.fromisoformat(f"{d}T{t // 100:02}:{t % 100:02}:00+08:00")
                q = {
                    k: round(
                        px
                        * (1 + 0.009 * math.sin(j / 45 + n) + 0.003 * math.sin(i + n)),
                        2,
                    )
                    for n, (k, px) in enumerate(base.items())
                }
                if i % 5 == 4:
                    # An explicitly synthetic downside stress path for execution tests.
                    q[YK] = round(base[YK] * (1 - 0.075 * j / 241), 2)
                q[SH] = round(p.line + direction * (10 + 4 * math.sin(j / 40)), 2)
                q[CY] = round(p.growth + 8 + 6 * math.sin(j / 30), 2)
                q[KC] = round(p.star + 5 + 4 * math.sin(j / 40), 2)
                q.update(
                    sector=round(math.sin(j / 35) + 0.85, 3),
                    amount=round((42000 if i % 3 == 0 else 22100) * (j + 1) / 242, 2),
                    down=10 + i % 25,
                )
                if t >= 1130:
                    q["noon"] = 21000 if i % 3 == 0 else 11050
                hist[t] = q[SH]
                model = evaluate(p, t, q, hist, first)
                ticks = {
                    k: {
                        "px": q[k],
                        "prev": v,
                        "volume": 10000 + j * 100,
                        "upper": round(v * 1.1, 2),
                        "lower": round(v * 0.9, 2),
                        "stamp": dt.isoformat(),
                        "change": round((q[k] / v - 1) * 100, 2),
                    }
                    for k, v in base.items()
                }
                for _, k, n, key in jobs(model, ticks, ledger(fills, d), dt, done):
                    try:
                        f = match(k, n, ticks[k], dt, ledger(fills, d))
                        f.update(rule=key)
                        fills.append(f)
                        first = first or key == "first"
                        done.add((k, key))
                    except ValueError as exc:
                        model["events"]["skip" + key] = str(exc)
                for key, msg in model["events"].items():
                    if key not in seen:
                        seen.add(key)
                        log.append(
                            {
                                "t": t,
                                "key": key,
                                "msg": msg,
                                "q": q,
                                "checks": model["checks"],
                                "windows": model["windows"],
                            }
                        )
                frames.append(
                    [t, q, model["branch"], [w["status"] for w in model["windows"]]]
                )
            values = {k: q[k] for k in base}
            rev = reconcile(
                d, fills, ticks, seen, model["branch"], None, r["scenarios"]
            )
            reviews.append(rev)
            dataset.append(
                {
                    "report": r,
                    "frames": frames,
                    "log": log,
                    "review": rev,
                    "stats": stats(reviews, fills),
                }
            )
        else:
            values = {
                k: round(v * (1 + rng.uniform(-0.012, 0.012)), 2)
                for k, v in base.items()
            }
        source.append(
            [
                d,
                round(
                    (source[-1][1] if source else 100) * (1 + rng.uniform(-0.03, 0.03)),
                    2,
                ),
            ]
        )
        rows = {}
        for k, v in values.items():
            bars[k].append([d, base[k], v])
            rows[k] = {
                "name": names[k],
                "px": v,
                "prev": base[k],
                "change": round((v / base[k] - 1) * 100, 2),
                "stamp": d + "T15:00:00+08:00",
                "pe": rng.randint(12, 85),
                "turn": rng.randint(1, 10),
                "flow": round(rng.uniform(-1.2, 2.4), 2),
                "flowDay": d + "T15:00:00+08:00",
            }
        up = rng.randint(25, 70)
        moods.append(
            {
                "day": d,
                "up": up,
                "down": 10 + i % 25,
                "height": i % 5 + 2,
                "seal": round(100 * up / (up + 12), 2),
                "amount": (42000 if i % 3 == 0 else 22100)
                if i >= 80
                else rng.randint(14000, 23000),
                "rise": 2250 + i,
                "fall": 2700 - i,
            }
        )
    return dataset


def build():
    css = "".join(Path("static/" + x + ".css").read_text() for x in ("style", "v2"))
    shared = Path("static/app.js").read_text().split("let S,")[0]
    code = (
        shared
        + Path("static/report.js").read_text()
        + Path("static/lab.js").read_text()
    )
    data = generate()
    payload = json.dumps(
        data, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).replace("<", "\\u003c")
    html = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><link rel="icon" href="data:,"><title>观潮 · 离线演练</title>
    <meta name="viewport" content="width=device-width,initial-scale=1"><style>{css}main{{margin:auto;max-width:1260px}}</style></head>
    <body><main><header><h1>观潮　离线演练</h1><b class="tag amber">演示数据 · 无真实订单</b><button onclick="printCard()">打印执行卡</button></header>
    <div id="page"><div class="toolbar"><select id="session" onchange="selectDay()"></select><button onclick="showLab()">分时撮合</button><button onclick="showReport()">计划全文</button><button onclick="showPnL()">收盘对账</button><button id="back" hidden onclick="location.href='/'">返回在线版</button></div><div id="desk"></div></div></main><dialog id="dialog"></dialog>
    <script>const DATA={payload};{code}</script></body></html>"""
    Path("offline.html").write_text(html)
    print(
        len(data),
        sum(len(x["frames"]) for x in data),
        sum(len(x["review"]["fills"]) for x in data),
        data[-1]["stats"]["drawdown"],
    )


if __name__ == "__main__":
    build()
