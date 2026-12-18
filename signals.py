"""One decision list shared by the app, the browser and the notification recorder."""

from datetime import datetime

import strategy
from config import BF, BOOK, CONFIG, YK
from feeds import market
from plan import CORE


def build(rows, account, opened, dt, plan, state, enabled, has_plan, profile="classic"):
    out = []
    cfg = CONFIG["radar"]
    today = dt.date()
    model = has_plan and plan.day >= today
    t = dt.hour * 100 + dt.minute
    for k, r in rows.items():
        if k in CORE[:4] or k == "sh000300":
            continue
        px, m = r["px"], market(k)
        old = (dt - datetime.fromisoformat(r["stamp"])).total_seconds()
        reason = (
            "跨源价差异常"
            if r.get("conflict")
            else "休市复核"
            if not opened[m] or r.get("closeOnly")
            else "报价过期"
            if not -2 <= old <= CONFIG["alerts"]["fresh"]
            else "缺成交量"
            if not r.get("volume")
            else ""
        )
        pos = account["pos"].get(k, {})
        qty = pos.get("qty", 0)
        available = qty - (pos.get("today", 0) if m == "CN" else 0)
        tracked = model and k in BOOK
        candidate = tracked and k in (BF, YK)
        model_qty = tracked and BOOK[k][1] > 0
        current = enabled and plan.day == today
        side, rule, watch, checks, active = (
            "wait",
            "等待条件",
            "尚无明确方向",
            [],
            False,
        )
        stop = goal = zone = None
        if tracked:
            stop, goal = plan.stops[k]
        elif qty and pos.get("cost"):
            stop = round(pos["cost"] * cfg["stop"], 3)
            goal = round(pos["cost"] * cfg["take"], 3)
        second = bool(
            k == BF
            and current
            and "second" in state["events"]
            and stop < px < goal
            and qty * px < CONFIG["paper"]["cash"]["CN"] * 0.03
        )
        if (qty or model_qty) and not second:
            side = "sell"
            rule = "持仓风控" if qty else "模型持仓"
            checks = [
                {"label": f"止损 ≤ {stop}", "ok": px <= stop, "value": px},
                {"label": f"目标 ≥ {goal}", "ok": px >= goal, "value": px},
            ]
            reduction = bool(
                model_qty
                and current
                and "reduce" in state["events"]
                and BOOK[k][1] > BOOK[k][2]
            )
            hit = px <= stop or px >= goal or reduction
            watch = (
                "触及止损线"
                if px <= stop
                else "触及目标线"
                if px >= goal
                else "破位分批减仓"
                if reduction
                else f"距止损 {100 * (px - stop) / px:.1f}%"
            )
            if tracked and not current:
                reason = reason or "等待当日计划"
            if m == "CN" and not (945 <= t < 1130 or 1300 <= t < 1450):
                reason = reason or "非执行窗口"
            active = hit and not reason
        elif candidate:
            side = "buy"
            zone = plan.bf if k == BF else plan.yak
            leg = "yak" if k == YK else "second" if t >= 1130 and current else "first"
            w = next(x for x in state["windows"] if x["key"] == leg)
            rule = "计划首选" if k == BF else "计划辅助"
            checks = w["checks"]
            reason = reason or ("等待当日计划" if not current else "")
            active = bool(
                not reason and w["status"] == "已触发" and leg in state["events"]
            )
            if active:
                watch = "分支、时段、买区与风控全部满足"
            elif not current:
                watch = f"计划买区 {zone[0]} – {zone[1]}"
            elif w["status"] != "未满足":
                watch = w["status"] + " · " + w["title"]
            else:
                watch = "待满足 · " + next(
                    (x["label"] for x in checks if x["ok"] is not True), "分时条件"
                )
        elif k in (BF, YK):
            watch = "等待核准的交易计划"
        elif all(r.get(f) is not None for f in ("ma5", "ma", "gap", "rsi")):
            checks = strategy.checks(r, profile)
            if all(x["ok"] for x in checks):
                side = "buy"
                rule = strategy.PROFILES[profile][0] + "观察"
                watch = f"MA5 {r['ma5']} · RSI6 {r['rsi']}"
                active = not reason and m != "CN"
                if m == "CN":
                    reason = reason or "计划外观察"
            else:
                watch = next(x["label"] for x in checks if not x["ok"]) + " 未满足"
        else:
            watch = "等待足够日线样本"
        if not active and reason not in (
            "",
            "休市复核",
            "计划外观察",
            "等待当日计划",
            "非执行窗口",
        ):
            side = "wait"
        if (
            active
            and side == "buy"
            and m == "CN"
            and (not r.get("upper") or px >= r["upper"])
        ):
            active = False
            reason = "涨停或缺限价"
        out.append(
            {
                "code": k,
                "side": side,
                "rule": rule,
                "note": watch,
                "checks": checks,
                "active": active,
                "block": reason,
                "zone": zone,
                "stop": stop,
                "goal": goal,
                "qty": qty,
                "available": available,
                "model": bool(tracked),
                "rank": (0 if active else 10)
                + (0 if qty else 1 if candidate else 2 if model_qty else 3),
            }
        )
    return sorted(out, key=lambda v: (v["rank"], v["code"]))


def notices(cards, rows):
    for x in cards:
        if not x["active"] or x["model"]:
            continue
        k = x["code"]
        direction = "买入观察" if x["side"] == "buy" else "卖出复核"
        r = rows[k]
        yield (
            2,
            "radar-" + x["side"] + k,
            "橙" if x["side"] == "buy" else "红",
            f"{direction} · {r['name']} {r['px']} · {x['note']}",
            {"quote": r, "decision": x},
        )
