"""Point-in-time inputs for the mainland rules. No order or account access."""

import asyncio
import logging
import re
from collections import defaultdict
from datetime import datetime, timedelta

import httpx

import capital
import feeds
import sources

LOG = logging.getLogger(__name__)
BAD_DATA = (
    httpx.HTTPError,
    LookupError,
    ValueError,
    TypeError,
    ArithmeticError,
    AttributeError,
)
BASE = "https://datacenter-web.eastmoney.com/api/data/v1/get"


def sec(k):
    return k[2:] + "." + k[:2].upper()


def stock(s):
    return s[-2:].lower() + s[:6]


def groups(items, n):
    items = sorted(items)
    for i in range(0, len(items), n):
        yield items[i : i + n]


async def report(c, name, fields, where, sort="SECUCODE", limit=500):
    async def page(i):
        for trial in range(3):
            try:
                r = await c.get(
                    BASE,
                    params={
                        "reportName": name,
                        "columns": fields,
                        "filter": where,
                        "pageNumber": i,
                        "pageSize": limit,
                        "source": "WEB",
                        "client": "WEB",
                        "sortColumns": sort,
                        "sortTypes": ",".join(
                            "-1" if "DATE" in k else "1" for k in sort.split(",")
                        ),
                    },
                    headers={"Referer": "https://data.eastmoney.com/"},
                    timeout=10,
                )
                r.raise_for_status()
                if len(r.content) > 4900000:
                    raise ValueError("size")
                data = r.json()
                if data.get("code") == 9201:
                    return [], 1
                if not data.get("result"):
                    raise ValueError(name + " " + str(data.get("message"))[:45])
                block = data["result"]
                return block["data"], block["pages"]
            except Exception:
                if trial == 2:
                    raise
                await asyncio.sleep(trial + 1)

    rows, pages = await page(1)
    if pages > 120:
        raise ValueError("分页越界")
    for batch in groups(range(2, pages + 1), 3):
        for more, _ in await asyncio.gather(*(page(i) for i in batch)):
            rows.extend(more)
        await asyncio.sleep(0.15)
    return rows


def top10(rows):
    if len(rows) != 10:
        return None
    names = {x.get("HOLDER_NAME") for x in rows}
    if None in names or len(names) != 10:
        return None
    # Equal holdings may share a rank, e.g. 3,4,4,6. Reject gaps and duplicate records.
    ordered = sorted(rows, key=lambda x: int(x["RANK"]))
    for i, x in enumerate(ordered):
        if int(x["RANK"]) != i + 1 and not (
            i
            and x["RANK"] == ordered[i - 1]["RANK"]
            and x["HOLD_NUM"] == ordered[i - 1]["HOLD_NUM"]
        ):
            return None
    if any(not x["HOLD_NUM"] for x in rows):
        return None
    balance = 0
    for r in rows:
        direction = r["DIRECTION"]
        if direction in ("新进", "增持"):
            balance += 1
        elif direction == "减持":
            change = r["HOLD_NUM_CHANGE"]
            if change is None or change >= 0:
                return None
            if -change * 3 >= r["HOLD_NUM"] - change:
                return False
            balance -= 1
        elif direction != "不变":
            return None
    return balance >= 0


def finance(rows, day):
    known = {
        x["REPORT_DATE"][:10]: x
        for x in rows
        if x.get("NOTICE_DATE")
        and x["NOTICE_DATE"][:10] <= day
        and x["REPORT_DATE"][:10] < day
    }
    if not known:
        return None
    period = max(known)
    if (datetime.fromisoformat(day) - datetime.fromisoformat(period)).days > 205:
        return None
    x = known[period]
    prior = known.get(str(int(period[:4]) - 1) + period[4:], {})
    checks = [
        ("R13", x.get("PARENTNETPROFITTZ"), x.get("DJD_DPNP_QOQ")),
        ("R14", x.get("KCFJCXSYJLRTZ"), x.get("KCFJCXSYJLR"), x.get("PARENTNETPROFIT")),
        ("R15", x.get("TOTALOPERATEREVETZ"), x.get("DJD_TOI_QOQ")),
    ]
    incomplete = False
    for rule, *nums in checks:
        if any(n is not None and n <= 0 for n in nums):
            return rule
        if None in nums:
            incomplete = True
            continue
        if rule == "R14" and nums[1] / nums[2] <= 0.7:
            return rule
    if incomplete or x.get("XSMLL") is None or prior.get("XSMLL") is None:
        return None
    return period if x["XSMLL"] >= prior["XSMLL"] else "R16"


async def fundamentals(c, day, quotes, progress=lambda x: None):
    keys = {
        k
        for k, r in quotes.items()
        if re.fullmatch(r"(sh60|sz00|sz30)\d{4}", k)
        and "ST" not in r["name"].upper()
        and "退" not in r["name"]
        and (r.get("cap") or 0) > 100
    }
    d = datetime.fromisoformat(day)
    counts = {"input": len(quotes), "cap": len(keys), "missing": 0}
    progress("核验上市日与行业")

    async def batch(name, group, fields="ALL", where="", sort="SECUCODE", limit=500):
        return await report(
            c,
            name,
            fields,
            "(SECUCODE in ("
            + ",".join('"' + sec(k) + '"' for k in group)
            + "))"
            + where,
            sort,
            limit,
        )

    async def load(name, items, n, *args):
        async def safe(g):
            try:
                return await batch(name, g, *args)
            except Exception:
                LOG.warning("V1 missing batch %s %s", name, g[0], exc_info=True)
                return []

        data = defaultdict(list)
        batches = list(groups(items, n))
        for i in range(0, len(batches), 3):
            for block in await asyncio.gather(*(safe(g) for g in batches[i : i + 3])):
                for x in block:
                    k = stock(x["SECUCODE"])
                    if k in items:
                        data[k].append(x)
            await asyncio.sleep(0.12)
        return data

    org = await load(
        "RPT_F10_BASIC_ORGINFO", keys, 80, "SECUCODE,LISTING_DATE,INDUSTRYCSRC1"
    )
    cal = feeds.calendar("CN")
    session = cal.date_to_session(day)
    for _ in range(60):
        session = cal.previous_session(session)
    cutoff = str(session.date())
    gaps = {
        k: "上市日" for k in keys if not org.get(k) or not org[k][0].get("LISTING_DATE")
    }
    industry = {
        k: r[0]["INDUSTRYCSRC1"]
        for k, r in org.items()
        if r[0].get("LISTING_DATE") and r[0]["LISTING_DATE"][:10] <= cutoff
    }
    counts["l1"] = len(industry)
    progress("核验连续两期股东户数")
    holders = await load(
        "RPT_HOLDERNUM_DET",
        industry,
        50,
        "SECUCODE,END_DATE,PRE_END_DATE,HOLDER_NUM_RATIO,HOLD_NOTICE_DATE",
        f"(END_DATE>='{(d - timedelta(days=295)).date()}')",
        "END_DATE,SECUCODE",
    )
    passed = {}
    missing = []
    for k in industry:
        rows = {
            x["END_DATE"][:10]: x
            for x in holders[k]
            if x.get("HOLD_NOTICE_DATE")
            and x["HOLD_NOTICE_DATE"][:10] <= day
            and x["END_DATE"][:10] <= day
        }
        a = rows[max(rows)] if rows else {}
        b = rows.get(str(a.get("PRE_END_DATE"))[:10], {})
        if (
            a.get("HOLDER_NUM_RATIO") is None
            or b.get("HOLDER_NUM_RATIO") is None
            or max(rows) < str((d - timedelta(days=205)).date())
        ):
            missing.append(k)
        elif a["HOLDER_NUM_RATIO"] < -5 and b["HOLDER_NUM_RATIO"] < 0:
            passed[k] = [max(rows), a["HOLDER_NUM_RATIO"], b["HOLDER_NUM_RATIO"]]
    backup = await load(
        "RPT_F10_EH_HOLDERNUM",
        missing,
        5,
        "SECUCODE,END_DATE,NOTICE_DATE,HOLDER_TOTAL_NUM",
        f"(END_DATE>='{(d - timedelta(days=400)).date()}')",
        "END_DATE,SECUCODE",
        40,
    )
    counts["recovered"] = 0
    for k in missing:
        rows = {
            x["END_DATE"][:10]: x["HOLDER_TOTAL_NUM"]
            for x in backup[k]
            if x.get("NOTICE_DATE")
            and x["NOTICE_DATE"][:10] <= day
            and x["END_DATE"][:10] <= day
        }
        nums = [rows[d] for d in sorted(rows, reverse=True)[:3]]
        if (
            len(nums) < 3
            or not all(nums)
            or max(rows) < str((d - timedelta(days=205)).date())
        ):
            gaps[k] = "股东户数"
            continue
        counts["recovered"] += 1
        a, b, c0 = nums
        if a * 100 < b * 95 and b < c0:
            passed[k] = [max(rows), 100 * (a / b - 1), 100 * (b / c0 - 1)]
    counts["r12"] = len(passed)
    progress("核验归母、扣非、营收与毛利")
    results = await load(
        "RPT_F10_FINANCE_MAINFINADATA",
        passed,
        6,
        "SECUCODE,NOTICE_DATE,REPORT_DATE,PARENTNETPROFIT,KCFJCXSYJLR,XSMLL,TOTALOPERATEREVETZ,PARENTNETPROFITTZ,KCFJCXSYJLRTZ,DJD_TOI_QOQ,DJD_DPNP_QOQ",
        f"(REPORT_DATE>='{(d - timedelta(days=585)).date()}')",
        "REPORT_DATE",
        40,
    )
    qualified = {}
    for k in passed:
        verdict = finance(results[k], day)
        if verdict is None:
            gaps[k] = "财务披露"
        elif verdict.startswith("R"):
            counts[verdict] = counts.get(verdict, 0) + 1
        else:
            qualified[k] = verdict
    counts["r16"] = len(qualified)
    progress("核验十大股东与概念板块")
    accepted = {}
    for period in set(qualified.values()):
        todo = {k for k in qualified if qualified[k] == period}
        blocks = await load(
            "RPT_DMSK_HOLDERS",
            todo,
            4,
            "SECUCODE,END_DATE,RANK,HOLDER_NAME,HOLD_NUM,HOLD_NUM_CHANGE,DIRECTION,REPORT_TYPE,NOTICE_DATE",
            f"(END_DATE='{period}')",
            "SECUCODE",
            40,
        )
        for k in todo:
            v = top10(
                [
                    r
                    for r in blocks[k]
                    if r.get("NOTICE_DATE")
                    and r["NOTICE_DATE"][:10] <= day
                    and r.get("REPORT_TYPE") == "定期报告"
                ]
            )
            if v is None:
                gaps[k] = "十大股东"
            if v:
                accepted[k] = {
                    "name": quotes[k]["name"],
                    "period": period,
                    "holders": passed[k],
                    "industry": industry[k],
                }
    board = await load(
        "RPT_F10_CORETHEME_BOARDTYPE", accepted, 2, "ALL", "", "SECUCODE", 40
    )
    for k, info in accepted.items():
        info["themes"] = sorted(
            {
                r["BOARD_NAME"]
                for r in board[k]
                if r.get("BOARD_NAME")
                and (
                    r.get("BOARD_TYPE") == "概念"
                    or r.get("IS_PRECISE") == "1"
                    and not r.get("BOARD_TYPE")
                )
            }
        )
    counts["missing"] = len(gaps)
    counts["gaps"] = gaps
    counts["l2"] = len(accepted)
    return {"day": day, "counts": counts, "pool": accepted}


async def flow(c, k, days, dt):
    # For a late restart recover the actual 10:00 sample, never a later substitute.
    result = {}
    try:
        r = await c.get(
            f"{capital.QQ}?code={k}&type=todayFundTrend,todayFundFlow,historyFundFlow&klineNeedDay=5",
            timeout=4,
        )
        body = r.json()
        for d in days:
            result[d] = capital.qq_day(body, k, d, None)
        trend = body["data"]["todayFundTrend"]
        if trend["stockCode"] == k and body["code"] == 0:
            for x in trend["minList"]:
                ts = datetime.strptime(x["time"], "%Y%m%d%H%M").replace(tzinfo=feeds.CN)
                if (
                    ts.date() == dt.date()
                    and ts <= dt
                    and capital.price_ok(x["Price"], None)
                ):
                    v = capital.amount(x["MainNetInflow"])
                    if ts.hour == 10 and ts.minute == 0:
                        result["morning"] = v
                    if ts.hour == 15 and ts.minute == 0:
                        result["close"] = v
                    if capital.fresh(ts, dt):
                        result.update(now=v, ts=ts.isoformat())
    except BAD_DATA:
        LOG.debug("V1 unavailable flow for %s", k, exc_info=True)
    for d in days:
        if result.get(d) is None:
            try:
                result[d] = await sources.money(c, k, d)
            except BAD_DATA:
                LOG.debug("V1 daily fallback %s", k, exc_info=True)
    if (
        dt.hour >= 10
        and result.get("morning") is None
        or dt.hour >= 15
        and result.get("close") is None
    ):
        try:
            sid = ("1." if k.startswith("sh") else "0.") + k[2:]
            data = (
                await c.get(
                    feeds.EM
                    + f"fflow/kline/get?secid={sid}&klt=1&lmt=250&fields1=f1,f2,f3,f7&fields2=f51,f52,f53,f54,f55,f56",
                    timeout=4,
                )
            ).json()["data"]
            if data["code"] == k[2:]:
                for row in data["klines"]:
                    ts, value, *_ = row.split(",")
                    if ts == str(dt.date()) + " 10:00":
                        result.setdefault("morning", capital.amount(value))
                    if dt.hour >= 15 and ts == str(dt.date()) + " 15:00":
                        result.setdefault("close", capital.amount(value))
        except BAD_DATA:
            LOG.debug("V1 minute fallback %s", k, exc_info=True)
    return result


async def minutes(c, k, dt, scale):
    r = await c.get(
        "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData",
        params={"symbol": k, "scale": scale, "ma": "no", "datalen": 140},
        headers={"Referer": "https://finance.sina.com.cn/"},
        timeout=5,
    )
    r.raise_for_status()
    rows = [
        (datetime.fromisoformat(x["day"]).replace(tzinfo=feeds.CN), float(x["close"]))
        for x in r.json()
    ]
    rows = [(t, p) for t, p in rows if t <= dt and p > 0]
    if (
        len(rows) < 35
        or rows[-1][0].date() != dt.date()
        or (dt - rows[-1][0]).total_seconds() > scale * 60 + 600
    ):
        return []
    return [p for _, p in rows]
