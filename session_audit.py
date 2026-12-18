"""Read-only single-session acceptance sampler for a local desktop installation."""

from collections import Counter
from datetime import datetime, timedelta
import argparse
import json
import os
from pathlib import Path
import time

import httpx
from feeds import CN, calendar
import manual
import capital
from pulse import code


def now():
    return datetime.now(CN)


def observe(state, t):
    b = state["handbook"]
    day = str(t.date())
    phase = manual.when(t)
    tm = t.strftime("%H:%M")
    intraday = "09:30" <= tm < "11:30" or "13:00" <= tm < "15:00"
    expected = day if tm >= "09:30" else b["prior"]
    main = {}
    missing = []
    proxy = []
    quote_gaps = []
    issues = []
    if state["old"]:
        issues.append("行情暂停")
    if b["issue"] or b.get("capitalError"):
        issues.append("采集异常")
    if b["phase"] != phase:
        issues.append("窗口滞后")
    if abs((t - datetime.fromisoformat(b["stamp"])).total_seconds()) > 35:
        issues.append("计划陈旧")
    if "09:30" <= tm < "15:00" and (not b["locked"] or b["missed"]):
        issues.append("缺有效定档")
    if tm >= "15:00" and b["day"] <= day:
        issues.append("未滚动至次日")
    for x in b["items"]:
        k = x["code"]
        if not code(k):
            issues.append("混入非个股")
        r = state["rows"].get(k)
        if not x.get("confirmed") or not r or (intraday and not manual.fresh(r, t)):
            quote_gaps.append(k)
        stamp = x.get("flowStamp") or ""
        if (
            k in quote_gaps
            or x.get("flow") is None
            or stamp[:10] != expected
            or (
                intraday
                and (
                    len(stamp) < 16
                    or not capital.fresh(datetime.fromisoformat(stamp), t)
                )
            )
        ):
            missing.append(k)
        elif x["flowSource"] == capital.PROXY:
            proxy.append(k)
        else:
            main[k] = x["flowSource"]
    if not b["items"]:
        issues.append("股票池为空")
    if b["passed"] != sum(bool(x["passed"] and x["confirmed"]) for x in b["items"]):
        issues.append("筛选计数不符")
    actions = []
    for a in b["actions"]:
        if a["side"] == "buy" and (
            a["code"] not in main
            or b["branch"] != "守住"
            or b["daytype"] not in ("进攻日", "换结构日")
            or not ("10:45" <= tm < "11:30" or "13:00" <= tm < "14:30")
        ):
            issues.append("买入条件需复核")
        logged = any(
            a["name"] in x[2] and a["why"] in x[2] and x[1][:5] == day[5:]
            for x in state["log"]
        )
        actions.append(
            dict(
                id=a["id"],
                side=a["side"],
                why=a["why"],
                qty=a["qty"],
                logged=logged,
                ack=a["ack"],
            )
        )
    return dict(
        at=t.isoformat(timespec="seconds"),
        stamp=b["stamp"],
        phase=b["phase"],
        day=b["day"],
        locked=b["locked"],
        missed=b["missed"],
        auction=b["auction"],
        daytype=b["daytype"],
        answers=b["answers"],
        branch=b["branch"],
        line=b["line"],
        chosen=[x["code"] for x in b["chosen"]],
        passed=[x["code"] for x in b["items"] if x["confirmed"] and x["passed"]],
        count=len(b["items"]),
        sources=main,
        missing=missing,
        proxy=proxy,
        quoteGaps=quote_gaps,
        gapDetails={
            k: {
                "quoteGap": k in quote_gaps,
                "lastCapital": b.get("capitalGaps", {}).get(k),
            }
            for k in missing
        },
        routeErrors={
            k: v["error"]
            for k, v in b["feeds"].items()
            if k in capital.PROVIDERS and v.get("error")
        },
        actions=actions,
        issues=issues,
        intraday=intraday,
        alerts=[x[0] for x in state["log"] if x[1][:5] == day[5:]][:10],
        routes={
            k: [v["hits"], v["n"]]
            for k, v in b["feeds"].items()
            if k in capital.PROVIDERS
        },
    )


def summarize(rows, day):
    start = datetime.fromisoformat(day + "T09:15:00+08:00")
    phases = {}
    live = []
    switches = 0
    recovered = 0
    prev = {}
    issues = Counter()
    gaps = Counter()
    actions = {}
    minutes = set()
    auction = set()
    last = None
    maxgap = 0
    timestamps = set()
    for row in rows:
        issues.update(row["issues"])
        if "phase" not in row:
            continue
        t = datetime.fromisoformat(row["at"])
        phase = row["phase"]
        if t.date().isoformat() != day:
            continue
        if start <= t <= start + timedelta(minutes=345):
            if last:
                maxgap = max(maxgap, (t - last).total_seconds())
            last = t
        if row["day"] == day:
            auction.update(row["auction"])
        if t >= start and not any(
            x in row["issues"] for x in ("窗口滞后", "行情暂停", "计划陈旧")
        ):
            minutes.add(t.strftime("%H:%M"))
        timestamps.add(row["stamp"])
        stats = phases.setdefault(
            phase, dict(n=0, passed=0, chosen=0, types=set(), branches=set())
        )
        stats["n"] += 1
        for k in ["passed", "chosen"]:
            stats[k] = max(stats[k], len(row[k]))
        stats["types"].add(row["daytype"])
        stats["branches"].add(row["branch"])
        if row["intraday"]:
            main = row["sources"]
            live.append((len(main), row["count"]))
            gaps.update(row["missing"])
            for k, v in main.items():
                if k in prev:
                    if not prev[k]:
                        recovered += 1
                    elif prev[k] != v:
                        switches += 1
            prev = {**main, **{k: None for k in row["missing"] + row["proxy"]}}
        for act in row["actions"]:
            old = actions.get(act["id"])
            if not old or act["logged"]:
                actions[act["id"]] = act
    expected = {(start + timedelta(minutes=i)).strftime("%H:%M") for i in range(346)}
    total = sum(n for _, n in live)
    coverage = (
        f"{100 * sum(ok for ok, _ in live) / total:.2f}%" if total else "无可用样本"
    )
    text = [
        f"# 观潮 · {day} 盘中验收",
        "",
        f"有效分钟 {len(expected & minutes)}/346（含午间及 15:00），相邻成功请求最大间隔 {maxgap:.0f} 秒。计划时间戳 {len(timestamps)} 个。",
        f"竞价快照 {', '.join(sorted(auction)) or '未取得'}。盘中主力有效股票样本比例 {coverage}，来源切换 {switches} 次，缺项恢复 {recovered} 次。",
        f"缺少有效采样的分钟 {', '.join(sorted(expected - minutes)) or '无'}。",
        f"异常采样计数 {dict(issues) or '无'}。资金缺项次数前十 {gaps.most_common(10) or '无'}。",
        "",
        "|阶段|快照数|最多初筛|最多入围|日型|分支|",
        "|---|---:|---:|---:|---|---|",
    ]
    for k in [x[2] for x in manual.STEPS[1:]]:
        s = phases.get(k)
        text.append(
            f"|{k}|{s['n']}|{s['passed']}|{s['chosen']}|{'、'.join(sorted(s['types']))}|{'、'.join(sorted(s['branches']))}|"
            if s
            else f"|{k}|0|—|—|未验证|—|"
        )
    text += ["", "## 信号与提醒", ""]
    for a in actions.values():
        text.append(
            f"- {a['id']} · {a['side']} · {'有对应日志' if a['logged'] else '未匹配日志，需复查'}"
        )
    if not actions:
        text.append("未采到活动信号。无触发样本时不能判断实际提醒送达。")
    text += [
        "",
        "该表统计本地 API 样本。行情中断、交易暂停和缺失数据均不补造。日志不能证明操作系统通知已经显示。",
    ]
    return "\n".join(text) + "\n"


def run(day, once=False, report=False):
    if not calendar("CN").is_session(day):
        raise ValueError("非沪深交易日")
    root = Path("local") / ("验收-" + day)
    root.mkdir(exist_ok=True, parents=True)
    raw = root / "session.jsonl"
    if not report:
        begin = datetime.fromisoformat(day + "T08:10:00+08:00")
        end = begin + timedelta(hours=7)
        with httpx.Client(
            base_url="http://127.0.0.1:8765", trust_env=False, timeout=4
        ) as client:
            while True:
                t = now()
                if not once and t < begin:
                    time.sleep(min(30, (begin - t).total_seconds()))
                    continue
                if not once and t >= end:
                    break
                try:
                    row = observe(client.get("/api/state").raise_for_status().json(), t)
                except Exception as exc:
                    row = dict(at=t.isoformat(), issues=[type(exc).__name__])
                if once:
                    print(json.dumps(row, ensure_ascii=False))
                    return
                with raw.open("a", encoding="utf8") as out:
                    out.write(json.dumps(row, ensure_ascii=False) + "\n")
                pause = 3 if "09:15" <= t.strftime("%H:%M") < "09:31" else 10
                time.sleep(max(1, pause - (now() - t).total_seconds()))
    rows = []
    for line in raw.read_text(encoding="utf8").splitlines() if raw.exists() else []:
        try:
            rows.append(json.loads(line))
        except ValueError:
            rows.append({"issues": ["采样文件行损坏"]})
    (root / "验收报告.md").write_text(summarize(rows, day), encoding="utf8")


if __name__ == "__main__":
    os.umask(0o077)
    p = argparse.ArgumentParser()
    p.add_argument(
        "day", type=lambda s: datetime.strptime(s, "%Y-%m-%d").date().isoformat()
    )
    p.add_argument("--once", action="store_true")
    p.add_argument("--report", action="store_true")
    a = p.parse_args()
    run(a.day, a.once, a.report)
