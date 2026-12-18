"""Only public read-only quotes. A failed instrument does not invalidate its peers."""

import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

from config import CONFIG
from feeds import ARCHIVE, CN, DT, NY, calendar, daily, fetch, number, quotes

ASIA = {
    "^N225": "日经225",
    "^KS11": "KOSPI",
    "^KQ11": "KOSDAQ",
    "^TWII": "台湾加权",
    "000660.KS": "SK 海力士",
    "005930.KS": "三星电子",
    "8035.T": "东京电子",
    "6857.T": "爱德万",
    "6146.T": "Disco",
    "6920.T": "Lasertec",
    "2330.TW": "台积电",
    "^TNX": "美债10Y",
    "DX-Y.NYB": "美元指数",
}
GLOBAL = [
    "us.DJI",
    "us.IXIC",
    "us.INX",
    "hkHSI",
    "usNVDA",
    "usSNDK",
    "usTSM",
    "usMU",
    "sh000300",
]
MACRO = [
    "hf_CHA50CFD",
    "hf_HSI",
    "hf_GC",
    "hf_SI",
    "hf_CL",
    "hf_HG",
    "fx_susdcnh",
    "fx_susdjpy",
    "fx_susdkrw",
    "gb_sox",
]
EXTRA = sorted({x for a in CONFIG["maps"].values() for x in a})


def session(stamp):
    t = stamp.astimezone(NY)
    m = t.hour * 60 + t.minute
    if not calendar("US").is_session(t.date().isoformat()):
        return "休市"
    end = calendar("US").session_close(t.date().isoformat()).tz_convert(NY)
    if 240 <= m < 570:
        return "盘前"
    if 570 <= m < end.hour * 60 + end.minute:
        return "常规"
    if m == end.hour * 60 + end.minute:
        return "收盘"
    if m < 1200 and m >= 780:
        return "盘后"
    return "夜盘待授权"


def point(name, px, prev, stamp, source, phase):
    if px <= 0 or prev <= 0:
        raise ValueError
    return {
        "name": name,
        "px": px,
        "prev": prev,
        "change": round(100 * (px / prev - 1), 3),
        "stamp": stamp.isoformat(),
        "beijing": stamp.astimezone(CN).isoformat(),
        "source": source,
        "phase": phase,
    }


async def overseas(c, code):
    r = await c.get(
        "https://query1.finance.yahoo.com/v8/finance/chart/"
        + code
        + "?interval=1d&range=6mo",
        timeout=7,
    )
    data = r.json()["chart"]["result"][0]
    meta = data["meta"]
    tz = ZoneInfo(meta["exchangeTimezoneName"])
    t = datetime.fromtimestamp(meta["regularMarketTime"], tz)
    pairs = [
        [datetime.fromtimestamp(ts, tz).date().isoformat(), float(px)]
        for ts, px in zip(data["timestamp"], data["indicators"]["quote"][0]["close"])
        if px and px > 0 and ts <= meta["regularMarketTime"]
    ]
    d = t.date().isoformat()
    prev = [px for day, px in pairs if day < d][-1]
    phase = "当地日线"
    if (
        code.endswith((".KS", ".T"))
        or code.startswith("^N")
        or code in ("^KS11", "^KQ11", "^TWII", "2330.TW")
    ):
        phase = (
            "收盘"
            if (t.hour, t.minute)
            >= ((13, 30) if code in ("^TWII", "2330.TW") else (15, 30))
            else "盘中"
        )
    return point(
        ASIA[code], meta["regularMarketPrice"], prev, t, "Yahoo · B", phase
    ), pairs


async def macro(c):
    res = await c.get(
        "https://hq.sinajs.cn/list=" + ",".join(MACRO),
        headers={"Referer": "https://finance.sina.com.cn"},
        timeout=6,
    )
    out = {}
    for line in res.content.decode("gb18030", "replace").splitlines():
        key, _, raw = line.partition('="')
        k = key.split("hq_str_")[-1]
        a = raw.rstrip('";').split(",")
        try:
            if k == "gb_sox":
                t = datetime.fromisoformat(a[3]).replace(tzinfo=CN).astimezone(NY)
                out[k] = point(
                    a[0], float(a[1]), float(a[26]), t, "新浪 · B", session(t)
                )
            elif k.startswith("hf_"):
                t = datetime.fromisoformat(a[12] + "T" + a[6]).replace(tzinfo=CN)
                out[k] = point(
                    a[13], float(a[0]), float(a[7]), t, "新浪 · B", "期货快照"
                )
            elif k.startswith("fx_"):
                t = datetime.fromisoformat(a[17] + "T" + a[0]).replace(tzinfo=CN)
                out[k] = point(
                    a[9], float(a[8]), float(a[3]), t, "新浪 · B", "外汇快照"
                )
        except (ValueError, IndexError):
            continue
    return out


async def mood(c, day):
    data = await asyncio.gather(
        *(
            fetch(
                c,
                DT.replace("DTPool", x + "Pool").replace("pagesize=1", "pagesize=200")
                + day.replace("-", ""),
            )
            for x in ["ZT", "DT", "ZB"]
        )
    )
    z, d, b = [
        r if r and str(r.get("qdate")) == day.replace("-", "") else {} for r in data
    ]
    up, down, burst = [x.get("tc") for x in [z, d, b]]
    peak = (
        max((x["lbc"] for x in z.get("pool", []) if "lbc" in x), default=None)
        if len(z.get("pool", [])) == up
        else None
    )
    seal = (
        round(100 * up / (up + burst), 2)
        if up != None and burst != None and up + burst
        else None
    )
    return {"day": day, "up": up, "down": down, "seal": seal, "height": peak}


async def context(c, days, cache=None):
    sem = asyncio.Semaphore(4)

    async def run(k):
        async with sem:
            try:
                return await overseas(c, k)
            except (httpx.HTTPError, LookupError, ValueError, TypeError):
                return None

    tasks = [run(k) for k in ASIA]
    a, b, now, prev, *over = await asyncio.gather(
        fetch(c, "https://qt.gtimg.cn/q=" + ",".join(GLOBAL + EXTRA), True),
        macro(c),
        mood(c, days[-1]),
        mood(c, days[-2]),
        *tasks,
        return_exceptions=True,
    )
    rec = quotes(a, GLOBAL + EXTRA) if isinstance(a, str) else {}
    world = b if isinstance(b, dict) else {}
    price = {}

    async def ts(k):
        async with sem:
            x = await daily(c, rec[k])
            return [[i[0], float(i[2])] for i in x]

    cache = cache or {}
    keys = [
        k
        for k in rec
        if (k in EXTRA or k in CONFIG["maps"] or k == "sh000300")
        and not (
            k.startswith(("sh", "sz"))
            and cache.get("prices", {}).get(k)
            and cache["prices"][k][-1][0] == days[-1]
        )
    ]
    for k, series in zip(
        keys, await asyncio.gather(*(ts(k) for k in keys), return_exceptions=True)
    ):
        if isinstance(series, list):
            price[k] = series
    for k, r in rec.items():
        t = datetime.fromisoformat(r["stamp"])
        world[k] = point(
            r["name"],
            r["px"],
            r["prev"],
            t,
            "腾讯 · B",
            session(t) if k.startswith("us") else ("收盘" if t.hour >= 16 else "日间"),
        )
    for k, x in zip(ASIA, over):
        if isinstance(x, tuple):
            world[k], price[k] = x
        elif cache.get("days") == days:
            saved = cache.get("world", {}).get(k)
            if (
                saved
                and saved["stamp"][:10] == days[-1]
                and saved["phase"] in ("收盘", "前收缓存")
            ):
                world[k] = {**saved, "phase": "前收缓存"}
    for x, day in [(now, days[-1]), (prev, days[-2])]:
        if not isinstance(x, dict):
            continue
        if ARCHIVE.exists() and day == "2026-12-16":
            from feeds import replay

            x["amount"] = replay()["frames"][-1]["q"]["amount"]
    for row, expected in ((prev, days[-2]), (now, days[-1])):
        if isinstance(row, dict):
            row["day"] = expected
    sectors = []
    if ARCHIVE.exists() and days[-1] == "2026-12-16":
        from feeds import replay

        sectors.append(
            [
                "半导体设备 BK1326",
                replay()["frames"][-1]["q"]["sector"],
                None,
                days[-1] + " 15:00",
            ]
        )

    # The aggregate feed is optional. Only use official timing fields for day alignment.
    async def breadth(code):
        data = await fetch(
            c,
            "https://push2.eastmoney.com/api/qt/stock/get?secid="
            + code
            + "&fields=f113,f114,f86",
        )
        if isinstance(data, dict) and isinstance(data.get("f86"), int):
            t = datetime.fromtimestamp(data["f86"], CN)
            if (
                t.date().isoformat() == days[-1]
                and t.hour >= 15
                and all(isinstance(data.get(x), int) for x in ["f113", "f114"])
            ):
                return data
        return None

    wide = await asyncio.gather(breadth("1.000001"), breadth("0.399001"))
    if all(wide) and isinstance(now, dict):
        now.update(rise=sum(v["f113"] for v in wide), fall=sum(v["f114"] for v in wide))
    try:
        industry = await fetch(
            c,
            "https://push2.eastmoney.com/api/qt/clist/get?pn=1&pz=20&fs=m:90+t:2&fields=f12,f14,f3,f62,f124&fltt=2&fid=f62&po=1",
        )
        diff = (industry or {}).get("diff") or {}
        for item in diff.values() if isinstance(diff, dict) else diff:
            ts = datetime.fromtimestamp(item.get("f124", 0), CN)
            if (
                ts.date().isoformat() == days[-1]
                and ts.hour >= 15
                and number(item.get("f62")) is not None
            ):
                sectors.append(
                    [
                        item["f14"],
                        number(item.get("f3")),
                        round(float(item["f62"]) / 1e8, 3),
                        ts.isoformat(),
                    ]
                )
    except (ValueError, TypeError, LookupError):
        pass
    return {
        "sectors": sectors,
        "world": world,
        "prices": price,
        "mood": [x if isinstance(x, dict) else {} for x in (prev, now)],
        "stamp": datetime.now(CN).isoformat(),
        "days": days,
    }
