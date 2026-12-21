"""Executable V1 strategy. Every weight and risk is in percentage points."""

from datetime import date
from math import floor
from statistics import fmean

import feeds

CAPS = (50, 40, 25, 10, 0)
SIZE = {"B1": 4, "B2": 3, "B3": 3, "B4": 2}
PRIORITY = (None, 1, 2, 1, 2, 0, 1, 1, 1, 2, 2, 0, 0, 1, 1, 2, 2, 2, 0)


def regime(up, down, amount, sh, ma):
    # Freeze the previous completed market at auction. Use the more defensive
    # bracket for overlaps and the unclassified gaps in table 7-1.
    i = 2
    if sh > ma and up > 55 and down < 13 and amount > 18390:
        i = 0
    elif sh > ma and 43 <= up <= 71 and 14 <= down <= 27:
        i = 1
    if amount < 14824 or up < 43:
        i = max(i, 2)
    if sh <= ma or down >= 28 or up < 1.63 * down:
        i = 3
    i = min(4, i + int(amount < 14824) + int(amount < 14000))
    if down >= 59:
        i = 4
    return {
        "tier": "ABCDE"[i],
        "cap": CAPS[i],
        "blocked": up >= 72 or down >= 28 or i == 4,
        "dip": up <= 42,
        "up": up,
        "down": down,
        "amount": amount,
        "sh": sh,
        "ma": ma,
    }


def macd(xs):
    fast = slow = xs[0]
    signal = 0
    out = []
    for x in xs:
        fast += (x - fast) * 2 / 13
        slow += (x - slow) * 2 / 27
        diff = fast - slow
        signal += (diff - signal) / 5
        out.append(diff - signal)
    return out


def streak(xs, sign=1):
    n = 0
    for x in reversed(xs):
        if x * sign <= 0:
            break
        n += 1
    return n


def divergence(xs):
    # Two confirmed local highs with falling positive MACD peaks.
    h = macd(xs)
    peaks = [
        i for i in range(26, len(xs) - 1) if xs[i - 1] < xs[i] > xs[i + 1] and h[i] > 0
    ]
    if len(peaks) < 2:
        return False
    i, j = peaks[-2:]
    return j == len(xs) - 2 and xs[j] > xs[i] and h[j] < h[i]


def first(xs, n, m):
    for i in range(len(xs), m, -1):
        if fmean(xs[i - n : i]) > fmean(xs[i - m : i]) and fmean(
            xs[i - 1 - n : i - 1]
        ) <= fmean(xs[i - 1 - m : i - 1]):
            return all(
                xs[j] >= fmean(xs[j + 1 - n : j + 1]) for j in range(i - 1, len(xs) - 1)
            )
    return False


def indicators(bars, q):
    px = q["px"]
    xs = [float(b[2]) for b in bars] + [px]
    if len(xs) < 61 or not (q.get("lo") and q.get("hi")):
        raise ValueError("日线缺失")
    m = {n: fmean(xs[-n:]) for n in (5, 10, 20, 30)}
    prev = {n: fmean(xs[-1 - n : -1]) for n in (5, 10, 30)}
    weekly = {date.fromisoformat(b[0]).isocalendar()[:2]: float(b[2]) for b in bars}
    weekly[date.fromisoformat(q["stamp"][:10]).isocalendar()[:2]] = px
    high, low = float(bars[-1][3]), float(bars[-1][4])
    bottom = low < min(float(bars[-2][4]), q["lo"]) and high < min(
        float(bars[-2][3]), q["hi"]
    )
    rate = 1.2 if q["code"].startswith("sz30") else 1.1
    limit = None
    for i in range(len(bars) - 1, 0, -1):
        if abs(xs[i] - floor(xs[i - 1] * rate * 100 + 0.500001) / 100) < 0.005:
            if min([float(b[4]) for b in bars[i + 1 :]] + [q["lo"]]) >= float(
                bars[i][4]
            ):
                limit = float(bars[i][4])
            break
    return {
        "ma5": m[5],
        "ma10": m[10],
        "ma20": m[20],
        "ma30": m[30],
        "rise5": m[5] > prev[5],
        "rise10": m[10] > prev[10],
        "first5": first(xs, 5, 10),
        "first10": first(xs, 10, 20),
        "cross": prev[10] <= prev[30] and m[10] > m[30],
        "prevLow": low,
        "limit": limit,
        "bottom": bottom,
        "green": streak(macd(xs), -1),
        "weekly": streak(macd(list(weekly.values()))) if len(weekly) >= 26 else None,
        "rsi": feeds.factors(bars, q["stamp"][:10], px)["rsi"],
    }


def technical(q, a, leader=False):
    if q.get("turn") is None or not 0 <= q["turn"] < 20:
        return "R18 换手"
    if a["rsi"] >= 70:
        return "R19 RSI6"
    change = 100 * (q["px"] / q["prev"] - 1)
    if change > 9 + 1e-8 or change >= 9 - 1e-8 and not leader:
        return "R20 涨幅"
    if q["px"] > a["ma20"] * 1.08:
        return "R21 偏离"
    if not a["ma5"] > a["ma10"] > a["ma20"]:
        return "R22 排列"
    return ""


def rank(rows):
    return sorted(
        rows, key=lambda x: (-x["bp"], abs(x["px"] / x["ma20"] - 1), x["code"])
    )[:10]


def window(t):
    return 1045 <= t <= 1130 or 1300 <= t < 1430


def entry(q, a, t, dip=False, add=False):
    if not window(t):
        return
    p = q["px"]
    if q.get("upper") and p >= q["upper"]:
        return
    if a["ma5"] * 0.99 <= p <= a["ma5"] * 1.005 and a["rise5"]:
        if add:
            return "加仓"
        if a["first5"] and q["lo"] > a["prevLow"]:
            return "B1"
    if add:
        return
    if (
        a["ma10"] * 0.98 <= p <= a["ma10"] * 1.01
        and a["rise10"]
        and a["first10"]
        and q["lo"] >= a["ma20"]
    ):
        return "B2"
    if t >= 1300 or dip:
        return
    if a["cross"]:
        return "B3"
    if (
        a["limit"]
        and min(a["ma20"], a["ma30"]) <= p <= max(a["ma20"], a["ma30"])
        and q["lo"] >= a["ma30"] * 0.97
        and a["green"] >= 3
        and a["bottom"]
    ):
        return "B4"


def stop(kind, a, cost):
    hard = max(a["ma20"] * 0.98, cost * 0.95)
    invalid = {
        "B1": a["ma10"],
        "B2": a["ma20"],
        "B3": a["ma30"],
        "B4": a.get("limit"),
        "加仓": a["ma10"],
    }[kind]
    return max(hard, invalid or 0)


def risk(p):
    return p["weight"] * max(0, 1 - p["stop"] / p["cost"])


def size(book, k, info, want, price, line, cap):
    if not 0 < line < price:
        return 0, "失效价不在成本下方"
    if not info.get("industry") or not info.get("themes"):
        return 0, "行业或题材待核"
    if any(
        sum(topic in p["themes"] for code, p in book.items() if code != k) >= 2
        for topic in info["themes"]
    ):
        return 0, "题材已满两只"
    single = 3 if info.get("leader") else 12
    remain = min(
        single - book.get(k, {}).get("weight", 0),
        25
        - sum(p["weight"] for p in book.values() if p["industry"] == info["industry"]),
        cap - sum(p["weight"] for p in book.values()),
    )
    if remain <= 0:
        return 0, "仓位已满"
    distance = 1 - line / price
    budget = min(
        1 - risk(book[k]) if k in book else 1, 2 - sum(map(risk, book.values()))
    )
    weight = max(0, floor(min(want, remain, budget / distance) * 100) / 100)
    return weight, "风险超限" if budget < min(want, remain) * distance else ""


def exit_rule(p, q, a, close=False, reverse=False, late=False):
    price = q["px"]
    if close:
        if price < max(a["ma20"] * 0.98, p["cost"] * 0.95):
            return 11, 1, "硬止损"
        if (
            p["kind"] == "B3"
            and a["ma10"] <= a["ma30"]
            or p["kind"] != "B3"
            and price < p["stop"]
        ):
            return 11, 1, "买点失效"
        if reverse:
            return 12, 0.5, "主力转负"
        if price < a["ma10"]:
            return 14, 1, "收盘破 MA10"
        if price < a["ma5"]:
            return 13, 0.5, "收盘破 MA5"
        n = a.get("weekly") or 0
        if n >= 5:
            return 15, 1, "周线红柱 ≥5"
        if n >= 3:
            return 15, 1 / 3, "周线红柱 ≥3"
    if a.get("div15"):
        return 16, 1, "15 分钟顶背离"
    if (a.get("red60") or 0) >= 7:
        return 16, 0.5, "60 分钟红柱 ≥7"
    if late:
        return 17, 0.5, "尾盘异动"


def notify(s, dt, n, k, msg, level=0, opening=False):
    key = f"{k}-{n}"
    now = dt.timestamp()
    prior = s["latest"].get(key)
    priority = PRIORITY[n]
    if prior is not None:
        last = s["alerts"][prior]
        if now - last["ts"] < 1800:
            if level <= last["level"] or last["escalated"]:
                return
            priority = max(0, last["priority"] - 1)
            level = max(level, last["level"])
            last["ack"] = True
        else:
            prior = None
    t = dt.hour * 100 + dt.minute
    quiet = not (915 <= t <= 1130 or 1300 <= t < 1500)
    send = (not quiet or priority == 0 and opening) and (priority == 0 or s["sent"] < 8)
    i = len(s["alerts"])
    s["latest"][key] = i
    s["alerts"].append(
        {
            "id": i,
            "ts": now,
            "time": dt.strftime("%H:%M:%S"),
            "code": k,
            "rule": n,
            "msg": msg,
            "priority": priority,
            "level": level,
            "escalated": prior is not None,
            "ack": False,
            "sent": send,
            "repeat": False,
        }
    )
    if send:
        s["sent"] += 1
        push(s, dt, i)


def push(s, dt, i, repeat=False):
    a = s["alerts"][i]
    key = f"v1-{i}-{int(repeat)}"
    msg = f"V1 模拟 P{a['priority']} {'复提醒 ' if repeat else ''}{a['code']} · {a['msg']}"
    s["outbox"].append((s["day"], key, dt.strftime("%m-%d %H:%M:%S"), msg))


def remind(s, dt):
    t = dt.hour * 100 + dt.minute
    for a in s["alerts"]:
        if (
            a["priority"] == 0
            and a["sent"]
            and not a["ack"]
            and not a["repeat"]
            and dt.timestamp() - a["ts"] >= 300
            and (915 <= t <= 1130 or 1300 <= t < 1500)
        ):
            push(s, dt, a["id"], True)
            s["sent"] += 1
            a["repeat"] = True
