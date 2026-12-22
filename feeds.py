import itertools
import json
import logging
import math
import sys
import time
from collections import deque
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from plan import CORE, SH, SZ, Plan, evaluate

ARCHIVE = Path("data/20261216/close.json")
CLOSE = json.loads(ARCHIVE.read_text()) if ARCHIVE.exists() else {"flows": {}}
CN = ZoneInfo("Asia/Shanghai")
NY = ZoneInfo("America/New_York")
DEFAULT = CORE + [
    "sh603986",
    "sh688120",
    "sh600171",
    "sz300567",
    "sh688012",
    "sh688981",
    "sh600584",
    "sh603501",
    "sz300308",
    "sz002415",
    "sh600519",
    "sz300750",
    "sz002594",
    "sh601318",
    "hk00700",
    "hk09988",
    "hk00981",
    "hk03690",
    "hk01810",
    "hk01211",
    "hk09618",
    "hk09888",
    "hk01024",
    "hk00388",
    "hk00005",
    "hk02318",
    "usNVDA",
    "usAMD",
    "usMU",
    "usTSM",
    "usASML",
    "usAVGO",
    "usAAPL",
    "usMSFT",
    "usGOOGL",
    "usAMZN",
    "usMETA",
    "usTSLA",
    "usINTC",
    "usORCL",
    "usQCOM",
    "usAMAT",
]


def market(code):
    return {"hk": "HK", "us": "US"}.get(code[:2], "CN")


def tz(m):
    return NY if m == "US" else CN


@lru_cache
def calendar(m):
    if hasattr(sys, "getandroidapilevel"):
        from market_calendar import Sessions

        return Sessions(m)
    import exchange_calendars as xc

    if m == "CN":
        from exchange_calendars.exchange_calendar_xshg import XSHGExchangeCalendar
        import pandas as pd

        # Provisional mainland dates from 国办发明电〔2026〕10号. Replace
        # with the exchange schedule when the upstream calendar is updated.
        if XSHGExchangeCalendar.precomputed_holidays().max().year < 2027:

            class Preliminary(XSHGExchangeCalendar):
                @classmethod
                def precomputed_holidays(cls):
                    days = super().precomputed_holidays()
                    for start, end in (
                        ("01-01", "01-03"),
                        ("02-05", "02-13"),
                        ("04-03", "04-05"),
                        ("05-01", "05-05"),
                        ("06-09", "06-09"),
                        ("09-15", "09-15"),
                        ("10-01", "10-07"),
                    ):
                        days = days.union(pd.date_range("2027-" + start, "2027-" + end))
                    return days

            return Preliminary(end="2027-12-31")
    return xc.get_calendar({"CN": "XSHG", "HK": "XHKG", "US": "XNYS"}[m])


def active(m, now):
    try:
        cal = calendar(m)
        t = now.replace(second=0, microsecond=0).astimezone(ZoneInfo("UTC"))
        return bool(cal.is_open_on_minute(t)) and not cal.is_break_minute(t)
    except (ValueError, IndexError):
        return False


def number(s):
    try:
        x = float(s)
        if math.isfinite(x):
            return x
    except (ValueError, TypeError):
        pass


BASE = "https://web.ifzq.gtimg.cn/appstock/app/"
EM = "https://push2his.eastmoney.com/api/qt/stock/"
SECTOR = (
    EM
    + "trends2/get?secid=90.BK1326&fields1=f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13&fields2=f51,f52,f53,f54,f55,f56,f57,f58&iscr=0&ndays=1"
)
DT = "https://push2ex.eastmoney.com/getTopicDTPool?ut=7eea3edcaed734bea9cbfc24409ed989&dpt=wz.ztzt&Pageindex=0&pagesize=1&sort=fund:asc&date="


async def fetch(client, url, raw=False):
    try:
        r = await client.get(url, timeout=2 if "qt.gtimg.cn/q=" in url else 6)
        r.raise_for_status()
        return r.content.decode("gb18030", "replace") if raw else r.json()["data"]
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as e:
        logging.getLogger(__name__).warning(
            "%s: %s", url.split("?")[0], type(e).__name__
        )
        return "" if raw else None


def quotes(raw, codes):
    result = {}
    for row in raw.splitlines():
        k, _, body = row.partition('="')
        k = k.removeprefix("v_")
        a = body.split("~")
        if k not in codes or len(a) < 40:
            continue
        try:
            m = market(k)
            stamp = datetime.strptime(
                a[30],
                {
                    "CN": "%Y%m%d%H%M%S",
                    "HK": "%Y/%m/%d %H:%M:%S",
                    "US": "%Y-%m-%d %H:%M:%S",
                }[m],
            ).replace(tzinfo=tz(m))
            px, prev = float(a[3]), float(a[4])
            if not (0 < px < 1e8 and 0 < prev < 1e8):
                continue
            # During the call auction the last trade can still be yesterday's.
            # Retain a separate estimate only for a two-sided matched level.
            indicative = None
            if m == "CN" and stamp.hour == 9 and 15 <= stamp.minute < 25:
                bid, ask = number(a[9]), number(a[19])
                if (
                    bid == ask
                    and (bid or 0) > 0
                    and (number(a[10]) or 0) > 0
                    and (number(a[20]) or 0) > 0
                ):
                    indicative = bid
            result[k] = {
                **({"indicative": indicative} if indicative else {}),
                "code": k,
                "name": a[1],
                "ticker": a[2],
                "market": m,
                "px": px,
                "floatCap": number(a[44]) if m == "CN" and len(a) > 44 else None,
                "cap": number(a[45]) if m == "CN" and len(a) > 45 else None,
                "open": number(a[5]),
                "hi": number(a[33]),
                "lo": number(a[34]),
                "prev": prev,
                "change": round(100 * (px / prev - 1), 2),
                "stamp": stamp.isoformat(),
                "pe": number(a[39]),
                "turn": number(a[38]) if m == "CN" else None,
                "amount": number(a[37]),
                "volume": number(a[36]),
                "upper": number(a[47]) if m == "CN" and len(a) > 48 else None,
                "lower": number(a[48]) if m == "CN" and len(a) > 48 else None,
            }
        except (IndexError, ValueError):
            continue
    return result


def factors(bars, day, px):
    closes = [float(b[2]) for b in bars if b[0] < day]
    s = closes + [px]
    if len(s) < 20:
        return {}
    ma = sum(s[-20:]) / 20
    # Wilder smoothing with a zero initial delta, matching ta.RSIIndicator.
    gain = loss = 0.0
    for a, b in itertools.pairwise(s):
        gain = (gain * 5 + max(0, b - a)) / 6
        loss = (loss * 5 + max(0, a - b)) / 6
    return {
        "ma": round(ma, 2),
        "gap": round(100 * (px / ma - 1), 2),
        "ma5": round(sum(s[-5:]) / 5, 2),
        "rsi": round(100 if loss == 0 else 100 - 100 / (1 + gain / loss), 1),
        "path": s[-30:],
    }


async def sina_daily(client, k):
    # Raw close fallback kept separate from the forward adjusted Tencent series.
    res = await client.get(
        "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData",
        params={"symbol": k, "scale": 240, "ma": "no", "datalen": 300},
        headers={"Referer": "https://finance.sina.com.cn/"},
        timeout=6,
    )
    res.raise_for_status()
    return [
        [a["day"], a["open"], a["close"], a["high"], a["low"], a["volume"], "sina_raw"]
        for a in res.json()
        if number(a["close"]) and float(a["close"]) > 0
    ]


def bar_source(data):
    if not data:
        return "暂无日线"
    return {"sina_raw": "新浪未复权", "yahoo_raw": "Yahoo 收盘价"}.get(
        str(data[-1][-1]), "腾讯日线"
    )


def valid_series(data, today):
    if not isinstance(data, list) or not data:
        return False
    last = ""
    try:
        for b in data:
            day = b[0]
            if (
                not last < day <= today
                or datetime.strptime(day, "%Y-%m-%d").date().isoformat() != day
            ):
                return False
            o, c, h, l, v = map(float, b[1:6])
            if (
                not all(math.isfinite(n) for n in (o, c, h, l, v))
                or not 0 < l <= min(o, c) <= max(o, c) <= h
                or v < 0
            ):
                return False
            last = day
    except (ValueError, IndexError, TypeError, KeyError, OverflowError):
        return False
    return True


async def yahoo_daily(client, code):
    m = market(code)
    symbol = str(int(code[2:])).zfill(4) + ".HK" if m == "HK" else code[2:]
    r = await client.get(
        "https://query1.finance.yahoo.com/v8/finance/chart/" + symbol,
        params={"range": "2y", "interval": "1d"},
        timeout=6,
    )
    r.raise_for_status()
    result = r.json()["chart"]["result"][0]
    meta = result["meta"]
    if meta["symbol"] != symbol or meta["currency"] != ("HKD" if m == "HK" else "USD"):
        return []
    rows = result["indicators"]["quote"][0]
    return [
        [
            datetime.fromtimestamp(stamp, tz(m)).date().isoformat(),
            *[rows[k][i] for k in ("open", "close", "high", "low", "volume")],
            "yahoo_raw",
        ]
        for i, stamp in list(enumerate(result["timestamp"]))[-300:]
    ]


class HistoryRoutes:
    """Route whole series, never splice providers with different adjustments."""

    def __init__(self):
        self.stats = {}
        self.sticky = {}

    def entry(self, m, name):
        return self.stats.setdefault(
            (m, name),
            {"busy": 0, "failures": 0, "until": 0, "samples": deque(maxlen=50)},
        )

    def order(self, m, code):
        names = ("腾讯日线", "新浪未复权" if m == "CN" else "Yahoo 收盘价")

        def score(name):
            info = self.entry(m, name)
            samples = info["samples"]
            mean = sum(t for _, t in samples) / len(samples) if samples else 0.5
            success = (1 + sum(ok for ok, _ in samples)) / (1 + len(samples))
            weight = 1 if name == names[0] else 0.45
            if self.sticky.get(code) == name:
                weight *= 4
            return (1 + info["busy"]) * (0.3 + mean) / (success * weight)

        return sorted(
            (n for n in names if self.entry(m, n)["until"] <= time.monotonic()),
            key=score,
        )

    def summary(self):
        out = []
        for (market_name, name), info in self.stats.items():
            samples = info["samples"]
            out.append(
                {
                    "market": market_name,
                    "name": name,
                    "requests": len(samples),
                    "hits": sum(ok for ok, _ in samples),
                    "busy": info["busy"],
                    "ms": round(1000 * sum(t for _, t in samples) / len(samples))
                    if samples
                    else None,
                    "pause": max(0, math.ceil(info["until"] - time.monotonic())),
                }
            )
        return out

    async def series(self, client, r):
        code, m = r["code"], r["market"]
        today = datetime.now(tz(m)).date().isoformat()
        best = []
        for name in self.order(m, code):
            info = self.entry(m, name)
            info["busy"] += 1
            start = time.monotonic()
            data = []
            try:
                if name == "腾讯日线":
                    key = "us" + r["ticker"] if m == "US" else code
                    prefix = {"CN": "", "HK": "hk", "US": "us"}[m]
                    d = await fetch(
                        client,
                        BASE + prefix + "fqkline/get?param=" + key + ",day,,,300,qfq",
                    )
                    if isinstance(d, dict) and isinstance(d.get(key), dict):
                        data = d[key].get("qfqday") or d[key].get("day") or []
                else:
                    data = await (
                        sina_daily(client, code)
                        if m == "CN"
                        else yahoo_daily(client, code)
                    )
                if not valid_series(data, today):
                    data = []
            except (
                httpx.HTTPError,
                ValueError,
                IndexError,
                KeyError,
                OverflowError,
                TypeError,
                OSError,
            ):
                data = []
            finally:
                info["busy"] -= 1
            info["samples"].append((bool(data), time.monotonic() - start))
            if not data:
                info["failures"] += 1
                if info["failures"] >= 3:
                    info["until"] = time.monotonic() + min(
                        90, 5 * 2 ** min(5, info["failures"] - 3)
                    )
                continue
            info.update(failures=0, until=0)
            if not best or (data[-1][0], len(data)) > (best[-1][0], len(best)):
                best = data
            if data[-1][0] >= r["stamp"][:10] and len(data) >= 100:
                break
        if best:
            self.sticky[code] = bar_source(best)
        return best


routes = HistoryRoutes()


async def daily(client, r):
    return await routes.series(client, r)


async def batch(client, keys):
    cn = [k for k in keys if market(k) == "CN" and k not in CORE[:4]]
    secids = ",".join(
        ["90.BK1326"] + [("1." if k.startswith("sh") else "0.") + k[2:] for k in cn]
    )
    url = (
        "https://push2.eastmoney.com/api/qt/ulist.np/get?fltt=2&secids="
        + secids
        + "&fields=f12,f14,f3,f62,f124"
    )
    data = await fetch(client, url)
    bycode = {k[2:]: k for k in cn}
    result = {}
    for r in (data or {}).get("diff") or []:
        if not isinstance(r, dict) or not isinstance(r.get("f124"), int):
            continue
        stamp = datetime.fromtimestamp(r["f124"], CN)
        code = r.get("f12")
        if code == "BK1326" and number(r.get("f3")) is not None:
            result["sector"] = stamp, float(r["f3"])
        if code in bycode and number(r.get("f62")) is not None:
            result[bycode[code]] = stamp, round(float(r["f62"]) / 1e8, 3)
    return result


def minutes(data, day):
    if not data or data.get("date") != day:
        return {}
    result = {}
    for row in data["data"]:
        a = row.split()
        t = int(a[0])
        if 930 <= t <= 1130 or 1300 <= t <= 1500:
            result[t] = (float(a[1]), float(a[3]))
    return result


def sector(data, day):
    if not data or data.get("code") != "BK1326" or not data.get("preClose"):
        return {}
    values = {}
    for x in data.get("trends") or []:
        a = x.split(",")
        if a[0][:10].replace("-", "") == day:
            values[int(a[0][-5:].replace(":", ""))] = round(
                100 * (float(a[2]) / data["preClose"] - 1), 4
            )
    return values


def amount(a, b):
    return round((a + b) / 1e8, 2)


@lru_cache
def replay():
    root = Path("data/20261216")
    p = Plan()
    days = {
        k: minutes(json.loads((root / (k + ".json")).read_text()), "20261216")
        for k in CORE
    }
    sec = sector(json.loads((root / "sector.json").read_text()), "20261216")
    history = {}
    log = []
    seen = set()
    frames = []
    for t in sorted(days[SH]):
        q = {k: d[t][0] for k, d in days.items() if t in d}
        history[t] = q[SH]
        q["amount"] = amount(days[SH][t][1], days[SZ][t][1])
        if t >= 1130:
            q["noon"] = amount(days[SH][1130][1], days[SZ][1130][1])
        if t in sec:
            q["sector"] = sec[t]
        if t == 1500:
            q["down"] = CLOSE["down"]
        result = evaluate(p, t, q, history)
        for key, msg in result["events"].items():
            if key not in seen:
                log.append({"t": t, "msg": msg})
                seen.add(key)
        frames.append({"t": t, "q": q})
    return {"frames": frames, "log": log, "plan": p.model_dump(mode="json")}
