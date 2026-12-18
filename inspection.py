"""Read-only coverage and research. This module cannot place orders."""

import asyncio
import json
import re
from datetime import datetime, timedelta
from functools import lru_cache
from statistics import median

import httpx

import strategy
from feeds import bar_source, calendar, market, tz, valid_series


@lru_cache(maxsize=64)
def previous(m, day):
    """Prior scheduled exchange session. Missing data may also be a suspension."""
    cal = calendar(m)
    d = datetime.fromisoformat(day).date()
    for i in range(1, 22):
        key = (d - timedelta(days=i)).isoformat()
        try:
            if cal.is_session(key):
                return key
        except (ValueError, IndexError):
            break
    return None


def clean(raw, now):
    return {
        k: v
        for k, v in raw.items()
        if valid_series(v, now.astimezone(tz(market(k))).date().isoformat())
    }


def stale_bars(bars, day, m):
    want = previous(m, day)
    return not bars or not want or not any(b[0] == want for b in bars[-12:])


def coverage(keys, live, saved, history, opened, now, fresh, backwards=()):
    out = []
    days = {m: now.astimezone(tz(m)).date().isoformat() for m in opened}
    for k in keys:
        m = market(k)
        r = live.get(k)
        cached = saved.get(k, {})
        b = history.get(k, [])
        problems = []
        if not r:
            problems.append(
                "报价时间倒退"
                if k in backwards
                else "仅有缓存"
                if cached
                else "未收到报价"
            )
        elif r.get("conflict"):
            problems.append("跨源价格冲突")
        elif opened[m]:
            age = (now - datetime.fromisoformat(r["stamp"])).total_seconds()
            if not -2 <= age <= fresh:
                problems.append("报价超时")
            elif not r.get("volume"):
                problems.append("缺成交量")
        else:
            reference = previous(m, days[m])
            try:
                cal = calendar(m)
                if (
                    cal.is_session(days[m])
                    and now.timestamp() >= cal.session_close(days[m]).timestamp() + 300
                ):
                    reference = days[m]
            except (ValueError, IndexError, KeyError):
                pass
            if reference and r["stamp"][:10] < reference:
                problems.append("收盘报价滞后")
        if not b:
            problems.append("缺少日线")
        elif stale_bars(b, days[m], m):
            problems.append("缺前一交易日日线")
        count = sum(1 for x in b if x[0] < days[m])
        if b and count < 100:
            problems.append(f"样本 {count}/100")
        show = r or cached
        out.append(
            {
                "code": k,
                "name": show.get("name", k),
                "market": m,
                "px": show.get("px"),
                "stamp": show.get("stamp"),
                "provider": show.get("provider"),
                "cache": not r and bool(cached),
                "received": bool(r),
                "closeOnly": bool(r and r.get("closeOnly")),
                "source": bar_source(b),
                "count": count,
                "last": b[-1][0] if b else None,
                "issues": problems,
                "opened": opened[m],
            }
        )
    return out


async def evaluate_pool(keys, bars, dt):
    # Use copies of the series references. Published lists are never mutated.
    groups = {k: [] for k in strategy.PROFILES}
    skipped = []
    for k in keys:
        day = dt.astimezone(tz(market(k))).date().isoformat()
        try:
            if stale_bars(bars.get(k), day, market(k)):
                raise ValueError
            study = await asyncio.to_thread(strategy.study, bars[k], day, 10)
            if not study.get("results"):
                raise ValueError
            for result in study["results"]:
                groups[result["key"]].append(result["late"])
        except (
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            OverflowError,
            ZeroDivisionError,
        ):
            skipped.append(k)
    return {
        "stamp": dt.isoformat(),
        "total": len(keys),
        "skipped": skipped,
        "profiles": [
            {
                "name": strategy.PROFILES[k][0],
                "trades": sum(x["trades"] for x in a),
                "idle": sum(not x["trades"] and not x["holding"] for x in a),
                "net": round(median(x["net"] for x in a), 2) if a else None,
                "draw": round(median(x["draw"] for x in a), 2) if a else None,
            }
            for k, a in groups.items()
        ],
    }


PROMPT = """你是观潮的数据质量复核员。输入仅含本机统计与待复核标签。
按可能造成误读的程度，给输入的标签排序。报价缺失、过期、冲突优先；其次检查日线与样本量；
交易稀少时警示空仓偏差。禁止给出交易指令、价格预测、仓位或收益承诺。
仅输出 JSON 对象，字段 order 是完整的标签数组。不得添加、修改或遗漏标签。"""


def concerns(items, study):
    flags = []
    if any(not x["received"] for x in items):
        flags.append("报价缺失")
    if any(
        any(
            y in x["issues"]
            for y in ("跨源价格冲突", "报价超时", "缺成交量", "收盘报价滞后")
        )
        for x in items
    ):
        flags.append("行情质量")
    if study["skipped"]:
        flags.append("日线不足")
    if any(
        p["idle"] * 2 > study["total"] - len(study["skipped"])
        for p in study["profiles"]
    ):
        flags.append("空仓偏差")
    flags.append("历史局限")
    return flags


async def prioritize(model, flags, study, transport=None):
    if not re.fullmatch(r"[A-Za-z0-9_./:-]{1,80}", model):
        raise ValueError
    values = {k: study[k] for k in ("total", "profiles")}
    values.update(skipped=len(study["skipped"]), labels=flags)
    async with (
        httpx.AsyncClient(
            transport=transport, trust_env=False, follow_redirects=False, timeout=12
        ) as c,
        c.stream(
            "POST",
            "http://127.0.0.1:11434/v1/chat/completions",
            json={
                "model": model,
                "temperature": 0,
                "max_tokens": 220,
                "stream": False,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": PROMPT},
                    {"role": "user", "content": json.dumps(values, ensure_ascii=False)},
                ],
            },
        ) as r,
    ):
        r.raise_for_status()
        buf = bytearray()
        async for chunk in r.aiter_bytes():
            if len(buf) + len(chunk) > 32768:
                raise ValueError
            buf.extend(chunk)
    chosen = json.loads(json.loads(buf)["choices"][0]["message"]["content"])["order"]
    if not isinstance(chosen, list) or sorted(chosen) != sorted(flags):
        raise ValueError
    return chosen


def live_summary(scan, items):
    out = dict(scan)
    if scan.get("result"):
        current = concerns(items, scan["result"])
        out["flags"] = [x for x in scan.get("flags", []) if x in current]
        out["flags"] = [x for x in current if x not in out["flags"]] + out["flags"]
    out.pop("nextManual", None)
    return out
