"""Read-only public data adapters. All timestamps on the board use Beijing time."""

import asyncio
import json
import re
import time
from datetime import datetime

import httpx

import feeds
from config import SH, SZ
from feeds import CN, calendar, number

WORLD = {
    "hf_CHA50CFD": "富时中国 A50 期货",
    "gb_sox": "费城半导体",
    "gb_$ixic": "纳斯达克",
    "gb_$dji": "道琼斯",
    "gb_$inx": "标普 500",
    "hf_NQ": "纳指期货",
    "znb_NKY": "日经 225",
    "znb_KOSPI": "韩国综合",
    "hf_OIL": "布伦特原油",
    "hf_CL": "WTI 原油",
    "hf_GC": "黄金期货",
    "DINIW": "美元指数",
}
SINA = "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
RANK = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData?num=100&sort=changepercent&asc=0&symbol=&_s_r_a=page&"
FLOW = SINA + "MoneyFlow.ssl_bkzj_"


def dates(dt):
    cal = calendar("CN")
    day = cal.date_to_session(dt.date().isoformat(), direction="next")
    if str(day.date()) == str(dt.date()) and dt.hour >= 15:
        day = cal.next_session(day)
    prev = cal.previous_session(day)
    return tuple(str(x.date()) for x in [day, prev, cal.previous_session(prev)])


def globals_board(s):
    result = {}
    for key, body in re.findall(r'var hq_str_([^=]+)="([^"]*)"', s):
        if key not in WORLD or not body:
            continue
        a = body.split(",")
        try:
            if key.startswith("hf_"):
                px = float(a[0])
                chg = (px / float(a[7]) - 1) * 100
                stamp = a[12] + " " + a[6]
            elif key.startswith("gb_"):
                px, chg, stamp = float(a[1]), float(a[2]), a[3]
            elif key.startswith("znb_"):
                px, chg, stamp = float(a[1]), float(a[3]), a[6] + " " + a[7]
            else:
                px = float(a[1])
                chg = (px / float(a[3]) - 1) * 100
                stamp = a[10] + " " + a[0]
            if 0 < px < 1e7 and abs(chg) < 100:
                result[key] = dict(
                    name=WORLD[key],
                    px=round(px, 3),
                    change=round(chg, 3),
                    stamp=datetime.fromisoformat(stamp).isoformat(),
                )
        except (ValueError, IndexError, ZeroDivisionError):
            continue
    return result


def breadth(s):
    m = re.search(
        r"(\d{4}-\d\d-\d\d)[^<>]{0,60}?(\d+)家涨停，(\d+)家跌停，(\d+)家上涨，(\d+)家下跌",
        s,
    )
    if not m:
        return {}
    d, u, l, a, b = m.groups()
    return dict(day=d, up=int(u), down=int(l), rise=int(a), fall=int(b))


def volumes(raw):
    grouped = []
    for k in (SH, SZ):
        days = {}
        for rec in raw.get(k, []):
            seq = {}
            for row in rec["data"]:
                a = row.split()
                if len(a) >= 4 and number(a[3]) is not None and float(a[3]) > 0:
                    seq[a[0]] = float(a[3]) / 1e8
            days[str(datetime.strptime(rec["date"], "%Y%m%d").date())] = seq
        grouped.append(days)
    a, b = grouped
    merged = {}
    for day in sorted(a.keys() & b.keys(), reverse=True):
        d = {i: a[day][i] + b[day][i] for i in sorted(a[day].keys() & b[day].keys())}
        if d:
            merged[day] = d
    if not merged:
        return {}
    day = next(iter(merged))
    curr = merged[day]
    prev = [s for s in list(merged.values())[1:] if "1500" in s]
    last = next(reversed(curr))
    actual = curr[last]
    avg = sum(x["1500"] for x in prev[:3]) / 3 if len(prev) >= 3 else None
    projected = []
    base = prev[0]["1500"] if prev else None
    for t, value in curr.items():
        if prev and prev[0].get(t):
            projected.append([t, round((value / prev[0][t] - 1) * 100, 2)])
    est = (
        round(actual if last == "1500" else actual / prev[0][last] * base, 2)
        if last == "1500" or prev and prev[0].get(last)
        else None
    )
    return dict(
        day=day,
        minute=last,
        actual=round(actual, 2),
        previous=round(base, 2) if base else None,
        average=round(avg, 2) if avg else None,
        estimate=est,
        curve=projected,
        ratio=round(est / avg, 4) if avg and est else None,
    )


def industry(s):
    d = json.loads(s.partition("=")[2].strip().rstrip(";"))
    return {
        k: dict(
            name=a[1],
            px=round(float(a[3]), 3),
            change=round(float(a[5]), 2),
            amount=round(float(a[7]) / 1e8, 2),
        )
        for k, v in d.items()
        if len(a := v.split(",")) > 8
        and re.fullmatch("new_[a-z0-9]+", k)
        and 0 < float(a[3]) < 1e6
        and abs(float(a[5])) < 100
    }


def code(k):
    return isinstance(k, str) and bool(re.fullmatch(r"sh6\d{5}|sz(?:00|30)\d{4}", k))


def page(rows):
    out = {}
    for a in rows:
        if not isinstance(a, dict) or not code(k := a.get("symbol")):
            continue
        px, change = number(a.get("trade")), number(a.get("changepercent"))
        if not px or px <= 0 or change is None or not isinstance(a.get("name"), str):
            continue
        out[k] = dict(
            name=a["name"],
            px=px,
            change=change,
            turn=number(a.get("turnoverratio")),
            cap=round((number(a.get("mktcap")) or 0) / 10000, 2),
            pe=number(a.get("per")),
            turnover=number(a.get("amount")),
        )
    return out


def shortlist(pool):
    # Cheap market-wide tests only. Flow, history and a separate quote are
    # required before a stock can pass the handbook.
    eligible = [
        k
        for k, r in pool.items()
        if 5 < r["change"] < 9
        and r["cap"] >= 100
        and r["turn"] is not None
        and 0 <= r["turn"] < 20
        and (r["pe"] or 0) > 0
        and "ST" not in r["name"].upper()
        and "退" not in r["name"]
    ]
    return sorted(eligible, key=lambda k: (-(pool[k].get("turnover") or 0), k))


class Collector:
    def __init__(self, data):
        self.data = data
        self.health = {}
        self.gate = asyncio.Semaphore(5)

    async def read(self, c, key, url, parse):
        async with self.gate:
            start = time.monotonic()
            state = self.health.setdefault(
                key, dict(n=0, hits=0, domain=url.split("/")[2])
            )
            try:
                res = await c.get(
                    url,
                    timeout=5,
                    headers={"Referer": "https://finance.sina.com.cn/"}
                    if "sina." in url or "sinajs.cn" in url
                    else {},
                )
                res.raise_for_status()
                if len(res.content) > 3000000:
                    raise ValueError()
                val = parse(res.content)
                if not val:
                    raise ValueError()
                state.update(hits=state["hits"] + 1, error="")
                return val
            except (
                httpx.HTTPError,
                ValueError,
                KeyError,
                IndexError,
                TypeError,
                AttributeError,
                OverflowError,
            ) as e:
                state["error"] = type(e).__name__
            finally:
                state.update(
                    n=state["n"] + 1,
                    ms=int((time.monotonic() - start) * 1000),
                    time=datetime.now(CN).strftime("%H:%M:%S"),
                )

    async def discover(self, c, dt):
        # Stop at the lower bound of the handbook's gain band. A missing
        # page must not turn a network failure into a zero-stock market.
        d = self.data
        stamp = dt.isoformat()
        pool = {}
        gaps = []
        complete = False
        source = set()
        for i in range(1, 21):
            url = RANK + f"node=hs_a&page={i}"
            for host in ("vip.stock.finance.sina.com.cn", "money.finance.sina.com.cn"):
                rows = await self.read(
                    c,
                    "新浪 · A股涨幅榜"
                    if host.startswith("vip")
                    else "新浪 · 涨幅榜备用",
                    url.replace("vip.stock.finance.sina.com.cn", host),
                    lambda raw: page(json.loads(raw)),
                )
                if rows and rows.keys() - pool.keys():
                    source.add(host)
                    break
            else:
                gaps.append(i)
                if len(gaps) >= 2:
                    break
                continue
            pool.update(rows)
            if next(reversed(rows.values()))["change"] <= 5:
                complete = not gaps
                break
            if i % 3 == 0:
                await asyncio.sleep(0.25)
        scan = dict(
            at=stamp,
            pages=i,
            missing=gaps,
            complete=complete,
            read=len(pool),
            sources=sorted(source),
        )
        d["discovery"] = scan
        if not pool:
            return
        picks = shortlist(pool)
        scan["eligible"] = len(picks)
        # Keep prior candidates on an incomplete page set, but never
        # represent them as newly observed by this scan.
        if not complete:
            picks = list(dict.fromkeys(picks + d.get("picks", [])))
        d.update(pool=pool, rankTime=stamp, picks=picks)

    async def poll(self, c, dt, deep=False):
        target, prior, before = dates(dt)
        d = self.data
        stamp = dt.isoformat()

        async def save(k, key, url, parse):
            x = await self.read(c, key, url, parse)
            if x:
                d[k] = x
                d.setdefault("seen", {})[k] = stamp

        async def turns():
            async def one(k):
                return await self.read(
                    c,
                    "腾讯 · 五日分时",
                    feeds.BASE + "day/query?code=" + k,
                    lambda b: json.loads(b)["data"][k]["data"],
                )

            a, b = await asyncio.gather(one(SH), one(SZ))
            if a and b:
                v = volumes({SH: a, SZ: b})
                if v:
                    d["vol"] = v

        work = [
            save(
                "world",
                "新浪 · 全球指数期货",
                "https://hq.sinajs.cn/list=" + ",".join(WORLD),
                lambda b: globals_board(b.decode("gb18030", "replace")),
            )
        ]
        if deep or target == str(dt.date()) and 9 <= dt.hour <= 15:
            work.extend(
                [
                    turns(),
                    save(
                        "breadth",
                        "乐咕 · 市场家数",
                        "https://www.legulegu.com/stockdata/market-activity",
                        lambda b: breadth(b.decode()),
                    ),
                    save(
                        "boards",
                        "新浪 · 行业行情",
                        "https://vip.stock.finance.sina.com.cn/q/view/newSinaHy.php",
                        lambda b: industry(b.decode("gb18030", "replace")),
                    ),
                ]
            )
        await asyncio.gather(*work)
        if (
            len(d.get("world", {})) < len(WORLD)
            or d.get("seen", {}).get("world") != stamp
        ):
            for sub in (list(WORLD)[:5], list(WORLD)[5:]):
                got = await self.read(
                    c,
                    "新浪 · 外盘分组重试",
                    "https://hq.sinajs.cn/list=" + ",".join(sub),
                    lambda b: globals_board(b.decode("gb18030", "replace")),
                )
                if got:
                    d.setdefault("world", {}).update(got)
        if not deep:
            return

        raw = await self.read(
            c,
            "新浪 · 行业资金",
            FLOW + "bk?page=1&num=100&sort=netamount&asc=0&fenlei=0",
            json.loads,
        )
        if raw:
            live = (
                target == str(dt.date())
                and dt.hour >= 9
                and (dt.hour > 9 or dt.minute >= 30)
            )
            day = target if live else prior
            ranks = {
                a["category"]: dict(
                    rank=i + 1, net=round(float(a["netamount"]) / 1e8, 3)
                )
                for i, a in enumerate(raw)
                if a.get("category") in d.get("boards", {})
                and number(a.get("netamount")) is not None
            }
            if ranks:
                d.update(ranks=ranks, sectorTime=stamp)
                # A date-free feed cannot backfill past sessions. Archive only after close on that session.
                if str(dt.date()) == prior and dt.hour >= 15:
                    by = d.setdefault("byday", {})
                    by[day] = ranks
                    for k in sorted(by)[:-6]:
                        del by[k]

                async def members(key):
                    result = await self.read(
                        c,
                        "新浪 · 板块成份",
                        RANK + "node=" + key + "&page=1",
                        lambda b: page(json.loads(b)),
                    )
                    if result:
                        d.setdefault("members", {})[key] = list(result)

                await asyncio.gather(*(members(k) for k in list(ranks)[:6]))
        await self.discover(c, dt)
        d["deep"] = stamp
