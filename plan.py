"""Minute-level plan evaluator. No network, brokerage or clock dependencies."""

from datetime import date

from pydantic import BaseModel, Field, PositiveFloat

if hasattr(BaseModel, "model_validate"):
    from pydantic import model_validator
else:
    from mobile_model import BaseModel, model_validator

from config import BF, BOOK, CONFIG, CY, KC, SH, SZ, YK

CORE = [SH, SZ, CY, KC, *BOOK]
WINDOWS = CONFIG["windows"]


class Plan(BaseModel):
    day: date = date(2026, 12, 16)
    line: PositiveFloat = 3602.09
    recovery: PositiveFloat = 3635
    growth: PositiveFloat = 2322.47
    star: PositiveFloat = 1317.68
    amount: PositiveFloat = 12500
    noon: PositiveFloat = 6000
    limit: int = Field(40, ge=0)
    bf: tuple[PositiveFloat, PositiveFloat] = (545, 566)
    yak: tuple[PositiveFloat, PositiveFloat] = (85, 89)
    stops: dict[str, tuple[PositiveFloat, PositiveFloat]] = {  # noqa: RUF012
        k: v[4:] for k, v in BOOK.items()
    }
    model_config = {"allow_inf_nan": False, "extra": "forbid"}  # noqa: RUF012

    @model_validator(mode="after")
    def ordered(self):
        if set(self.stops) != set(BOOK) or any(
            a >= b for a, b in [*self.stops.values(), self.bf, self.yak]
        ):
            raise ValueError("请核对区间和止损目标")
        for k, (a, b) in [(BF, self.bf), (YK, self.yak)]:
            if not self.stops[k][0] < a < b < self.stops[k][1]:
                raise ValueError("买区应在止损与目标之间")
        return self


def mins(t):
    return t // 100 * 60 + t % 100


def decision(history, line, t):
    # 16 consecutive observations span 15 elapsed minutes. Equality interrupts both runs.
    end = min(615, mins(t))
    for m in range(585, end + 1):
        run = [history.get(i // 60 * 100 + i % 60) for i in range(m - 15, m + 1)]
        if None in run:
            continue
        if min(run) > line:
            return "守住", m // 60 * 100 + m % 60
        if max(run) < line:
            return "破位", m // 60 * 100 + m % 60
    return ("观察中" if t < 1015 else "未确认"), None


def evaluate(p, t, q, history, first=False, locked=None):
    branch, at = locked or decision(history, p.line, t)
    missing = "缺数据"

    def check(label, key, fn):
        v = q.get(key)
        return {
            "label": label,
            "ok": None if v is None else fn(v),
            "value": v if v is not None else missing,
        }

    checks = [
        check(f"上证 > {p.line}", SH, lambda x: x > p.line),
        check("半导体设备 > 0%", "sector", lambda x: x > 0),
        check(f"两市累计 ≥ {p.amount:g} 亿", "amount", lambda x: x >= p.amount),
        check(f"创业板 ≥ {p.growth}", CY, lambda x: x >= p.growth),
        check(f"科创 50 ≥ {p.star}", KC, lambda x: x >= p.star),
        check(f"跌停 ≤ {p.limit} 家", "down", lambda x: x <= p.limit),
    ]
    if t >= 1130:
        checks.append(check(f"半日 ≥ {p.noon:g} 亿", "noon", lambda x: x >= p.noon))
    events = {}
    if 945 <= t <= 1500 and not 1130 < t < 1300:
        for code, (stop, target) in p.stops.items():
            px = q.get(code)
            if px is None:
                continue
            if px <= stop or px >= target:
                kind = "止损" if px <= stop else "目标"
                events[code + kind] = (
                    f"{BOOK[code][0]} {px} 触及{kind}线 {stop if px <= stop else target} · 核对持仓"
                )
        if q.get("down", 0) > p.limit:
            events["down"] = "跌停家数超限 · 暂停新增，复核总仓位"
        if q.get(KC, p.star) < p.star:
            events["star"] = "科创 50 破位 · 复核国产替代减半条件"
        if q.get(CY, p.growth) < p.growth:
            events["cy"] = "创业板低于风控线 · 暂停新增"
        if branch == "守住" and q.get(SH, p.line) < p.line:
            events["lost"] = "守住后再破位 · 暂停新增，人工复核"
        if t >= 1130 and q.get("noon", p.noon) < p.noon:
            events["noon"] = "半日量能不足 · 暂停新增"
    if t >= 1500 and q.get("amount", p.amount) < p.amount:
        events["amount"] = "收盘量能不足 · 次日复核仓位"
    if at:
        events["branch"] = (
            f"{branch}确认 · 目标上限 48%"
            if branch == "守住"
            else "破位确认 · 10:15 至 10:45 复核减仓至 34%"
        )
    windows = []
    for start, end, title, key in WINDOWS:
        cond = []
        if key == "reduce":
            side = "破位"
            desc = "43% → 34% · 分 2–3 笔，30 分钟内"
        else:
            side = "守住"
            code, zone = (YK, p.yak) if key == "yak" else (BF, p.bf)
            desc = f"{zone[0]:g} – {zone[1]:g}"
            cond = checks + [
                check(
                    f"买区 {desc}", code, lambda x, zone=zone: zone[0] <= x <= zone[1]
                )
            ]
            if key == "second":
                cond = cond + [
                    check(f"上证 ≥ {p.recovery}", SH, lambda x: x >= p.recovery),
                    {
                        "label": "已确认首笔",
                        "ok": first,
                        "value": "是" if first else "未确认",
                    },
                ]
        if branch in ("守住", "破位") and side != branch:
            status = "互斥"
        elif t >= end:
            status = "已结束"
        elif t < start:
            status = "待窗口"
        elif branch != side:
            status = "未定向"
        elif all(c["ok"] for c in cond):
            status = "已触发"
        else:
            status = "未满足"
        if status == "已触发":
            events[key] = (
                f"{'卖出复核' if key == 'reduce' else '买入观察'} · {title} 条件满足 · {desc} · 仅供复核"
            )
        windows.append(
            {
                "start": start,
                "end": end,
                "key": key,
                "title": title,
                "desc": desc,
                "status": status,
                "checks": cond,
            }
        )
    return {
        "branch": branch,
        "at": at,
        "checks": checks,
        "windows": windows,
        "events": events,
    }
