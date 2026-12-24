"""Independent, read-only quote adapters. Use exchange timestamps for selection."""

import asyncio
import math
import os
import time
from collections import Counter, deque
from datetime import datetime

import httpx

from config import CONFIG
from feeds import CN, EM, NY, active, market, number, quotes

CATALOG = {
    "lb": ("长桥 OpenAPI", "longbridge.com", "沪深个股 · 港美股 · 授权行情"),
    "qq": ("腾讯快照", "qt.gtimg.cn", "沪深 · 港股 r_hk · 美股常规"),
    "sina": ("新浪快照", "hq.sinajs.cn", "沪深 · 港股 rt_hk · 美股常规"),
    "alpaca": ("Alpaca", "data.alpaca.markets", "美股 · 授权快照"),
    "yahoo": ("Yahoo Finance", "query1.finance.yahoo.com", "美股备用 · 分批核验"),
    "trends": ("东财板块分时", "push2his.eastmoney.com", "半导体设备 · 分时备用"),
    "board": ("东财板块分钟线", "push2his.eastmoney.com", "半导体设备 BK1326"),
    "bulk": ("东财批量资金", "push2.eastmoney.com", "主力净额及板块"),
    "flow": ("东财资金日线", "push2his.eastmoney.com", "盘后研究 · 仅已收盘日期"),
    "limits": ("东财跌停池", "push2ex.eastmoney.com", "跌停家数 · 交易日校验"),
    "minute": ("腾讯分钟线", "web.ifzq.gtimg.cn", "沪深指数 · 半日成交额"),
}


def env():
    return (os.getenv("APCA_API_KEY_ID"), os.getenv("APCA_API_SECRET_KEY"))


def feed():
    return "sip" if os.getenv("APCA_FEED") == "sip" else "iex"


def sina(raw, codes):
    aliases = {
        (
            "rt_" + k
            if k.startswith("hk")
            else "gb_" + k[2:].lower()
            if k.startswith("us")
            else k
        ): k
        for k in codes
    }
    out = {}
    for row in raw.splitlines():
        tag, _, body = row.partition('="')
        k = aliases.get(tag.removeprefix("var hq_str_"))
        if not k:
            continue
        a = body.rstrip('";').split(",")
        m = market(k)
        try:
            if m == "CN":
                name, px, prev, vol, amt = (
                    a[0],
                    float(a[3]),
                    float(a[2]),
                    float(a[8]),
                    float(a[9]) / 10000,
                )
                stamp = datetime.fromisoformat(a[30] + "T" + a[31]).replace(tzinfo=CN)
            elif m == "HK":
                name, px, prev, vol, amt = (
                    a[1],
                    float(a[6]),
                    float(a[3]),
                    float(a[12]),
                    float(a[11]),
                )
                stamp = datetime.fromisoformat(
                    a[17].replace("/", "-") + "T" + a[18]
                ).replace(tzinfo=CN)
            else:
                # a[3] is publisher update time, including after-hours. a[25] dates the regular trade.
                name, px, prev, vol, amt = (
                    a[0],
                    float(a[1]),
                    float(a[26]),
                    float(a[10]),
                    number(a[30]),
                )
                ref = datetime.fromisoformat(a[3]).replace(tzinfo=CN).astimezone(NY)
                t = datetime.strptime(a[25].rsplit(" ", 1)[0], "%b %d %I:%M%p")
                stamp = t.replace(
                    year=ref.year - int(t.month == 12 and ref.month == 1), tzinfo=NY
                )
            if not (
                0 < px < 1e8
                and 0 < prev < 1e8
                and 0 <= vol < 1e15
                and number(amt) is not None
            ):
                continue
            out[k] = {
                "code": k,
                "name": name,
                "ticker": k[2:],
                "market": m,
                "px": px,
                "prev": prev,
                "volume": vol,
                "amount": amt,
                "hi": number(a[6] if m == "US" else a[4]),
                "lo": number(a[7] if m == "US" else a[5]),
                "stamp": stamp.isoformat(),
                "change": round((px / prev - 1) * 100, 2),
                "pe": None,
                "turn": None,
                "upper": None,
                "lower": None,
            }
        except (IndexError, ValueError, OverflowError):
            continue
    return out


def american(k, px, prev, vol, stamp):
    px, prev, vol = float(px), float(prev), float(vol)
    if not (0 < px < 1e8 and 0 < prev < 1e8 and 0 <= vol < 1e15 and stamp.tzinfo):
        raise ValueError("invalid trade")
    return {
        "code": k,
        "name": k[2:],
        "ticker": k[2:],
        "market": "US",
        "px": px,
        "prev": prev,
        "change": round((px / prev - 1) * 100, 2),
        "stamp": stamp.astimezone(NY).isoformat(),
        "volume": vol,
        "amount": None,
        "pe": None,
        "turn": None,
        "upper": None,
        "lower": None,
    }


TIMEOUTS = {"TimeoutError", "ConnectTimeout", "ReadTimeout", "WriteTimeout", "PoolTimeout"}
TRANSPORT_FAILURES = TIMEOUTS | {"ConnectError"}


async def pull(c, key, codes, *, budget=1.95):
    if key in ("qq", "sina"):
        if key == "qq":
            items = ["r_" + k if k.startswith("hk") else k for k in codes]
            url = "https://qt.gtimg.cn/q="
            headers = {}
        else:
            items = [
                "rt_" + k
                if k.startswith("hk")
                else "gb_" + k[2:].lower()
                if k.startswith("us")
                else k
                for k in codes
            ]
            url = "https://hq.sinajs.cn/list="
            headers = {"Referer": "https://finance.sina.com.cn/"}

        async def part(group):
            res = await c.get(url + ",".join(group), headers=headers, timeout=budget)
            res.raise_for_status()
            body = res.content.decode("gb18030", "replace")
            return (
                quotes(body.replace("v_r_hk", "v_hk"), codes)
                if key == "qq"
                else sina(body, codes)
            )

        # Bound each slice independently so a slow batch cannot erase its peers.
        results = await asyncio.gather(
            *(
                asyncio.wait_for(part(items[i : i + 50]), budget)
                for i in range(0, len(items), 50)
            ),
            return_exceptions=True,
        )
        if results and all(isinstance(r, BaseException) for r in results):
            # A failed connection in one slice must not mask a rate limit in another.
            for error in results:
                if isinstance(error, httpx.HTTPStatusError):
                    raise error
            raise results[0]
        return {
            k: v
            for group in results
            if isinstance(group, dict)
            for k, v in group.items()
        }
    if key == "yahoo":
        k = codes[0]
        res = await c.get(
            "https://query1.finance.yahoo.com/v8/finance/chart/"
            + k[2:]
            + "?range=1d&interval=1m",
            timeout=2,
        )
        res.raise_for_status()
        m = res.json()["chart"]["result"][0]["meta"]
        if m["symbol"] != k[2:]:
            return {}
        return {
            k: american(
                k,
                m["regularMarketPrice"],
                m["chartPreviousClose"],
                m["regularMarketVolume"],
                datetime.fromtimestamp(m["regularMarketTime"], NY),
            )
        }
    aid, secret = env()
    res = await c.get(
        "https://data.alpaca.markets/v2/stocks/snapshots",
        params={"symbols": ",".join(k[2:] for k in codes), "feed": feed()},
        headers={"APCA-API-KEY-ID": aid, "APCA-API-SECRET-KEY": secret},
        timeout=2,
    )
    res.raise_for_status()
    out = {}
    for symbol, d in res.json().items():
        k = "us" + symbol
        if k not in codes:
            continue
        try:
            t = d["latestTrade"]
            stamp = datetime.fromisoformat(t["t"]).astimezone(NY)
            if not (930 <= stamp.hour * 100 + stamp.minute <= 1600):
                continue
            out[k] = american(
                k, t["p"], d["prevDailyBar"]["c"], d["dailyBar"]["v"], stamp
            )
            out[k]["venue"] = feed()
        except (ValueError, TypeError, KeyError):
            continue
    return out


def select(groups, now, opened, prefer="auto", after=None):
    items = {}
    for sid, group in groups.items():
        for k, v in group.items():
            try:
                ts = datetime.fromisoformat(v["stamp"])
                age = now.timestamp() - ts.timestamp()
                if (
                    not ts.tzinfo
                    or age < -2
                    or not math.isfinite(v["px"])
                    or v["px"] <= 0
                    or not math.isfinite(v["prev"])
                    or v["prev"] <= 0
                    or v.get("market") != market(k)
                    or v.get("code", k) != k
                ):
                    continue
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            items.setdefault(k, []).append((sid, v, age))
    data = {}
    for k, options in items.items():
        cutoff = after.get(k) if after else None
        # Prefer full precision to the minute-only US secondary feed when both are fresh.
        def valid(a):
            return a <= CONFIG["alerts"]["fresh"]

        def rank(x, valid=valid, cutoff=cutoff):
            s, r, a = x
            # A preferred or slightly faster clock must not hide the only
            # tick that can advance a live plan. Keep all prices for conflict checks.
            usable = (
                0 <= a <= CONFIG["alerts"]["fresh"]
                and (r.get("volume") or 0) > 0
                and not r.get("closeOnly")
                and not r.get("conflict")
            )
            # A repeated preferred tick can be fresh but already consumed.
            # Give an eligible new tick priority only for an active plan.
            advances = False
            if cutoff is not None and opened[r["market"]] and usable:
                stamp = datetime.fromisoformat(r["stamp"])
                advances = stamp > cutoff and active(r["market"], stamp)
            return (
                advances,
                not opened[r["market"]] or usable,
                valid(a),
                s == prefer and valid(a),
                s in ("lb", "alpaca") and valid(a),
                -a,
                s == "qq",
            )

        sid, row, age = max(options, key=rank)
        v = dict(row, provider=sid, conflict=bool(row.get("conflict")))
        for other, r, b in options:
            if other == "qq" and sid != "qq":
                v["ticker"] = r["ticker"]
                v["name"] = r["name"]
                if (
                    r["stamp"][:10] == v["stamp"][:10]
                    and abs(r["prev"] / v["prev"] - 1) < 0.001
                    and abs(age - b) <= 10
                ):
                    for field in ("upper", "lower", "pe", "turn"):
                        v[field] = r[field]
                    for field in ("cap", "hi", "open", "lo"):
                        if r.get(field) is not None:
                            v[field] = r[field]
                    v["supplement"] = "qq"
            if (
                opened[v["market"]]
                and valid(age)
                and valid(b)
                and abs(age - b) <= 5
                and abs(r["px"] / v["px"] - 1) > 0.01
            ):
                v["conflict"] = True
        data[k] = v
    return data


class Sources:
    def __init__(self, history=None):
        self.stats = {k: deque((history or {}).get(k, []), maxlen=100) for k in CATALOG}
        self.retries = {}
        self.us_cache = {}
        self.live_counts = {}
        self.last_yahoo = -math.inf
        self.index = 0
        self.lb = Longbridge()

    def log(self, key, start, n, total=1, note=""):
        self.stats[key].append(
            [int(time.time()), round((time.monotonic() - start) * 1000), n, total, note]
        )
        if not n:
            misses = 0
            for rec in reversed(self.stats[key]):
                if rec[2]:
                    break
                misses += 1
            # Connection failures can be transient after resume. Preserve the
            # longer backoff for HTTP errors, including rate limiting.
            transient = key in ("qq", "sina") and note in TRANSPORT_FAILURES
            cap = 15 if transient else 120
            self.retries[key] = time.monotonic() + min(cap, 2 ** min(misses, 7))
        else:
            self.retries.pop(key, None)

    def ready(self, key):
        return time.monotonic() >= self.retries.get(key, 0)

    async def poll(self, c, codes, opened, prefer, after=None):
        usa = [k for k in codes if market(k) == "US"]
        # Avoid an empty poll if both public feeds had a brief outage at
        # the open. Never bypass a long backoff or an individual pause.
        public = ("qq", "sina")
        # Keep the fast path when either provider works. After joint
        # timeouts allow one longer round, still validating exchange times.
        slow = all(self.stats[k] and self.stats[k][-1][-1] in TIMEOUTS for k in public)
        repeated = slow and all(
            len(self.stats[k]) > 1 and self.stats[k][-2][-1] in TIMEOUTS
            for k in public
        )
        budget = 10 if repeated else 5
        start_poll = time.monotonic()
        retry_both = all(
            0 < self.retries.get(k, 0) - start_poll <= 8
            and (not self.stats[k] or self.stats[k][-1][-1] != "HTTPStatusError")
            for k in public
        ) and any(opened.get(market(code)) for code in codes)

        async def one(key, keys):
            if not keys or not (self.ready(key) or (retry_both and key in public)):
                return {}
            start = time.monotonic()
            try:
                if slow and key in public:
                    values = await asyncio.wait_for(
                        pull(c, key, keys, budget=budget), budget + 0.3
                    )
                else:
                    values = await asyncio.wait_for(
                        self.lb.read(keys) if key == "lb" else pull(c, key, keys), 2.2
                    )
                values = {
                    k: r
                    for k, r in values.items()
                    if k in keys
                    and select({key: {k: r}}, datetime.now(CN), opened, prefer)
                }
                ages = [
                    time.time() - datetime.fromisoformat(v["stamp"]).timestamp()
                    for v in values.values()
                    if opened[v["market"]]
                ]
                self.live_counts[key] = [
                    sum(-2 <= a <= CONFIG["alerts"]["fresh"] for a in ages),
                    len(ages),
                ]
                self.log(key, start, len(values), len(keys))
                return values
            except (
                httpx.HTTPError,
                TimeoutError,
                ValueError,
                KeyError,
                TypeError,
                IndexError,
                AttributeError,
                ImportError,
                RuntimeError,
                OverflowError,
            ) as e:
                self.log(key, start, 0, len(keys), type(e).__name__)
                return {}

        todo = {"qq": codes, "sina": codes}
        if all(lb_keys()):
            todo["lb"] = [
                k
                for k in codes
                if opened[market(k)]
                and k
                not in ("sh000001", "sz399001", "sh000688", "sz399006", "sh000300")
            ]
        if all(env()) and opened["US"]:
            todo["alpaca"] = usa
        # The premarket interval must not delay the first live sample.
        if (
            usa
            and self.ready("yahoo")
            and start_poll - self.last_yahoo >= (6 if opened["US"] else 180)
        ):
            todo["yahoo"] = [usa[self.index % len(usa)]]
            self.index += 1
            self.last_yahoo = start_poll
        groups = dict(
            zip(todo, await asyncio.gather(*(one(k, v) for k, v in todo.items())))
        )
        for k, v in groups.get("yahoo", {}).items():
            self.us_cache[k] = (time.monotonic(), v)
        groups["yahoo"] = {
            k: v
            for k, (t, v) in self.us_cache.items()
            if time.monotonic() - t < 20 and k in codes
        }
        return select(groups, datetime.now(CN), opened, prefer, after)

    def summary(self, rows):
        use = Counter(v.get("provider") for v in rows.values())
        result = []
        for key, (name, host, desc) in CATALOG.items():
            samples = list(self.stats[key])
            wait = max(0, math.ceil(self.retries.get(key, 0) - time.monotonic()))
            enabled = (key != "alpaca" or all(env())) and (
                key != "lb" or all(lb_keys())
            )
            if key == "alpaca":
                desc += " · " + feed().upper()
            result.append(
                {
                    "id": key,
                    "name": name,
                    "host": host,
                    "desc": desc,
                    "used": use[key],
                    "live": self.live_counts.get(key)
                    if samples and samples[-1][2]
                    else None,
                    "enabled": enabled,
                    "wait": wait,
                    "last": samples[-1] if samples else None,
                    "n": len(samples),
                    "rate": round(
                        sum(r[2] > 0 for r in samples) * 100 / len(samples), 1
                    )
                    if samples
                    else None,
                    "series": [int(r[2] > 0) for r in samples[-24:]],
                }
            )
        return result


BOARD = (
    EM
    + "kline/get?secid=90.BK1326&klt=1&fqt=1&lmt=2&end=20500101&fields1=f1,f2,f3,f4,f5,f6&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"
)


def board(data, now):
    if not data or data.get("code") != "BK1326" or not data.get("klines"):
        return
    prev = number(data.get("preKPrice"))
    if not prev or prev <= 0:
        return
    first = data["klines"][0].split(",")[0]
    if first != now.strftime("%Y-%m-%d 09:31"):
        return
    for row in reversed(data["klines"]):
        a = row.split(",")
        dt = datetime.fromisoformat(a[0]).replace(tzinfo=CN)
        if (
            0 <= (now - dt).total_seconds() <= 100
            and len(a) > 2
            and number(a[2])
            and float(a[2]) > 0
        ):
            return round((float(a[2]) / prev - 1) * 100, 4), dt.isoformat()


async def money(c, k, day):
    sid = ("1." if k.startswith("sh") else "0.") + k[2:]
    r = await c.get(
        EM
        + "fflow/daykline/get?secid="
        + sid
        + "&klt=101&lmt=10&fields1=f1,f2,f3,f7&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63",
        timeout=4,
    )
    r.raise_for_status()
    data = r.json()["data"]
    if not data or data.get("code") != k[2:]:
        return
    for line in reversed(data.get("klines") or []):
        a = line.split(",")
        if a[0] == day and len(a) > 1 and number(a[1]) is not None:
            return round(float(a[1]) / 1e8, 3)


def lb_keys():
    return tuple(
        os.getenv("LONGBRIDGE_" + k) for k in ("APP_KEY", "APP_SECRET", "ACCESS_TOKEN")
    )


def lb_symbol(k):
    return (str(int(k[2:])) if k.startswith("hk") else k[2:]) + "." + k[:2].upper()


def lb_rows(values, lookup):
    out = {}
    for v in values:
        k = lookup.get(v.symbol)
        if not k:
            continue
        m = market(k)
        zone = NY if m == "US" else CN
        stamp = v.timestamp.astimezone(zone)
        r = american(k, v.last_done, v.prev_close, v.volume, stamp)
        amount = float(v.turnover) / (10000 if m == "CN" else 1)
        if not math.isfinite(amount):
            continue
        r.update(market=m, stamp=stamp.isoformat(), amount=amount)
        out[k] = r
    return out


class Longbridge:
    """One read-only websocket context, one in-flight request."""

    def __init__(self):
        self.ctx = None
        self.job = None

    def get(self, keys):
        from longbridge.openapi import Config, QuoteContext

        if self.ctx is None:
            try:
                self.ctx = QuoteContext(
                    Config.from_apikey(*lb_keys(), enable_print_quote_packages=False)
                )
            except Exception as exc:
                raise RuntimeError("行情鉴权失败") from exc
        symbols = {lb_symbol(k): k for k in keys}
        names = list(symbols)
        out = {}
        try:
            for i in range(0, len(names), 50):
                out.update(lb_rows(self.ctx.quote(names[i : i + 50]), symbols))
        except Exception as error:
            self.ctx = None
            raise RuntimeError("行情订阅异常") from error
        return out

    async def read(self, keys):
        if self.job is not None and not self.job.done():
            raise TimeoutError
        self.job = asyncio.create_task(asyncio.to_thread(self.get, keys))
        self.job.add_done_callback(
            lambda task: None if task.cancelled() else task.exception()
        )
        return await asyncio.shield(self.job)
