"""Per-stock capital data. A provider timestamp is never the time we fetched it."""

import asyncio
import logging
import math
import re
import time
from datetime import datetime

import httpx

import feeds
import pulse
import sources

QQ = "https://proxy.finance.qq.com/cgi/cgi-bin/fundflow/hsfundtab"
STAR = "https://stock.quote.stockstar.com/capital_"
SINA = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.ssl_qsfx_lscjfb"
PROXY = "新浪 R0 备选"
BULK = "东财主力"
DAILY = "腾讯日资金"
MINUTE = "腾讯分钟资金"
DETAIL = "证券之星主力"
EAST = "东财日资金"
REF = "新浪逐股 R0"
EM_MIN = "东财分钟资金"
PROVIDERS = {
    DAILY: QQ,
    MINUTE: QQ,
    DETAIL: STAR,
    EAST: feeds.EM,
    REF: SINA,
    EM_MIN: feeds.EM,
}


def amount(v, scale=1e8):
    if isinstance(v, bool):
        raise ValueError()
    n = float(v) / scale
    if not math.isfinite(n) or abs(n) > 10000:
        raise ValueError()
    return round(n, 6)


def price_ok(value, px):
    return float(value) > 0 and (px is None or abs(float(value) - px) < 0.005)


def qq_day(data, k, day, px):
    if data["code"] != 0:
        return
    f = data["data"]
    if f["todayFundFlow"]["stockCode"] != k:
        return
    for row in f["historyFundFlow"]["oneDayKlineList"]:
        if row["date"] == day and price_ok(row["price"], px):
            return amount(row["mainNetIn"])


def unit(s):
    v = re.fullmatch(r"([-+]?\d+(?:\.\d+)?)(亿|万|元)", s.strip().replace(",", ""))
    if not v:
        raise ValueError()
    return amount(v[1], {"亿": 1, "万": 10000, "元": 1e8}[v[2]])


def star_day(text, k, day):
    if not re.search(r"<title>[^<]*\(" + k[2:] + r"\)[^<]*资金流向", text):
        return
    # For an earlier close use the dated detail, never the undated headline.
    if not re.search(r"超大单净流入</td>\s*<td[^>]*>大单净流入</td>", text):
        return
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", text, re.S):
        fields = [s.strip() for s in re.findall(r"<td[^>]*>([^<>]*)</td>", tr)]
        if len(fields) == 9 and fields[0] == day:
            if "最新交易日：" + day in text:
                v = re.search(
                    r"<span>主力净流入</span>\s*<strong[^>]*>([^<]+)</strong>", text
                )
                if v:
                    return unit(v[1])
            return round(unit(fields[1]) + unit(fields[3]), 6)


def sina_day(data, day, px):
    for row in data:
        if row["opendate"] == day and px is not None and price_ok(row["trade"], px):
            return amount(row["r0_net"])


def fresh(ts, dt):
    delta = (dt - ts).total_seconds()
    t = ts.hour * 100 + ts.minute
    return (
        dt.date() == ts.date()
        and -2 <= delta <= 90
        and (930 <= t <= 1130 or 1300 <= t <= 1500)
    )


def midday(dt):
    return 1130 <= dt.hour * 100 + dt.minute < 1300


def morning_snapshot(ts, dt):
    # Minute bars can be labelled by the start or end of the final interval.
    # Keep the original exchange timestamp. Never extend fresh() for trading.
    return (
        midday(dt)
        and ts.date() == dt.date()
        and ts.hour == 11
        and ts.minute in (29, 30)
        and ts <= dt
    )


def qq_min(data, k, dt):
    if data["code"] != 0:
        return
    trend = data["data"]["todayFundTrend"]
    if trend["stockCode"] != k:
        return
    latest = trend["minList"][-1]
    ts = datetime.strptime(latest["time"], "%Y%m%d%H%M").replace(tzinfo=feeds.CN)
    if (fresh(ts, dt) or morning_snapshot(ts, dt)) and price_ok(latest["Price"], None):
        return ts, amount(latest["MainNetInflow"])


def east_min(data, k, dt):
    if data["code"] != k[2:]:
        return
    cells = data["klines"][-1].split(",")
    ts = datetime.strptime(cells[0], "%Y-%m-%d %H:%M").replace(tzinfo=feeds.CN)
    if fresh(ts, dt) or morning_snapshot(ts, dt):
        return ts, amount(cells[1])


class Router:
    def __init__(self, desk):
        self.desk = desk
        self.app = desk.a
        self.health = desk.collector.health
        self.backoff = {}
        self.gate = asyncio.Semaphore(4)
        self.trigger = asyncio.Event()
        self.lock = asyncio.Lock()
        self.labels = self.app.get("capitalLabels", {})
        self.last = {}
        self.error = ""

    def ingest(self, k, ts, value, src, dt):
        if (
            not pulse.code(k)
            or not (fresh(ts, dt) or morning_snapshot(ts, dt))
            or not math.isfinite(value)
        ):
            return False
        old = self.app.flows.get(k)
        if old and datetime.fromisoformat(old[0]) > ts:
            return False
        self.app.flows[k] = [ts.isoformat(), value]
        self.labels[k] = [ts.isoformat(), src]
        return True

    def save_live(self):
        self.app.put("flows", self.app.flows)
        self.app.put("capitalLabels", self.labels)

    async def read(self, c, src, k, day, px, dt):
        sid = ("1." if k[:2] == "sh" else "0.") + k[2:]
        if src == EAST:
            # sources.money returns CNY 100m already.
            v = await sources.money(c, k, day)
            return None if v is None else amount(v, 1)
        if src == DAILY:
            url = f"{QQ}?code={k}&type=todayFundFlow,historyFundFlow&klineNeedDay=5"
        if src == MINUTE:
            url = f"{QQ}?code={k}&type=todayFundTrend&klineNeedDay=1"
        if src == DETAIL:
            url = STAR + k[2:] + ".shtml"
        if src == REF:
            url = f"{SINA}?daima={k}&page=1&num=5&sort=opendate&asc=0"
        if src == EM_MIN:
            url = (
                feeds.EM
                + f"fflow/kline/get?secid={sid}&klt=1&lmt=3&fields1=f1,f2,f3,f7&fields2=f51,f52,f53,f54,f55,f56"
            )
        res = await c.get(url, timeout=4)
        res.raise_for_status()
        if len(res.content) > 900000:
            raise ValueError()
        if src == DETAIL:
            return star_day(res.content.decode("utf-8"), k, day)
        if src == DAILY:
            return qq_day(res.json(), k, day, px)
        if src == REF:
            return sina_day(res.json(), day, px)
        if src == MINUTE:
            return qq_min(res.json(), k, dt)
        if src == EM_MIN:
            return east_min(res.json()["data"], k, dt)

    async def attempt(self, c, src, k, day, px, dt):
        async with self.gate:
            st = self.health.setdefault(
                src, dict(domain=PROVIDERS[src].split("/")[2], n=0, hits=0, failures=0)
            )
            start = time.monotonic()
            if self.backoff.get(src, 0) > start:
                return
            try:
                v = await self.read(c, src, k, day, px, dt)
                if v is None:
                    raise ValueError("empty")
                st.update(hits=st["hits"] + 1, failures=0, error="")
                self.backoff.pop(src, None)
                return v
            except (
                httpx.HTTPError,
                ValueError,
                TypeError,
                KeyError,
                IndexError,
                AttributeError,
                OSError,
                OverflowError,
            ) as e:
                st["error"] = (
                    "无匹配数据" if isinstance(e, ValueError) else type(e).__name__
                )
                # One empty stock must not disable a healthy provider for the rest.
                if isinstance(e, (httpx.HTTPError, OSError)):
                    st["failures"] += 1
                    if st["failures"] >= 3:
                        self.backoff[src] = time.monotonic() + min(
                            300, 15 * 2 ** min(st["failures"] - 3, 5)
                        )
            finally:
                st.update(
                    n=st["n"] + 1,
                    ms=round((time.monotonic() - start) * 1000),
                    time=self.app.now().strftime("%H:%M:%S"),
                )

    async def fill(self, c, keys, day, dt, live=False, force=False):
        async with self.lock:
            pending = []
            now = time.monotonic()
            for k in dict.fromkeys(keys):
                if not pulse.code(k):
                    continue
                if live:
                    rec = self.app.flows.get(k)
                    if rec and morning_snapshot(datetime.fromisoformat(rec[0]), dt):
                        continue
                    if (
                        rec
                        and 0
                        <= (dt - datetime.fromisoformat(rec[0])).total_seconds()
                        < 60
                    ):
                        continue
                else:
                    rec = self.desk.cashflows.get(k, {})
                    if rec.get("day") == day and rec.get("source") != PROXY:
                        continue
                if not force and self.last.get((live, day, k), 0) > now:
                    continue
                pending.append(k)
            if not pending:
                return
            chain = (MINUTE, EM_MIN) if live else (DAILY, DETAIL, EAST, REF)

            async def restore(k):
                row = self.desk.basis.get("rows", {}).get(k) or self.app.saved_rows.get(
                    k, {}
                )
                px = (
                    row.get("px")
                    if row.get("stamp", "")[:10] == day
                    and row["stamp"][11:16] >= "15:00"
                    and not row.get("conflict")
                    else None
                )
                for src in chain:
                    point = await self.attempt(
                        c, src, k, day, px, self.app.now() if live else dt
                    )
                    if point is None:
                        continue
                    if live:
                        if not self.ingest(k, *point, src, self.app.now()):
                            continue
                    else:
                        self.desk.cashflows[k] = dict(
                            day=day,
                            amount=point,
                            source=PROXY if src == REF else src,
                            route=src,
                            price=px if src in (REF, DAILY) else None,
                        )
                    break
                # A successful HTTP request can repeat the previous minute.
                # Base retry on the exchange timestamp, never the fetch time.
                delay = 65
                if live:
                    rec = self.app.flows.get(k)
                    age = (
                        (
                            self.app.now() - datetime.fromisoformat(rec[0])
                        ).total_seconds()
                        if rec
                        else 91
                    )
                    delay = max(4, min(10, 88 - age)) if age <= 90 else 8
                self.last[live, day, k] = time.monotonic() + delay

            for i in range(0, len(pending), 4):
                if i:
                    await asyncio.sleep(0.32)
                await asyncio.gather(*(restore(k) for k in pending[i : i + 4]))
            if live:
                self.save_live()
            else:
                self.desk.save("funds", self.desk.cashflows)
            self.last = {k: v for k, v in self.last.items() if v > time.monotonic()}

    async def loop(self, c):
        await self.app.first_poll.wait()
        while True:
            pause = 8
            try:
                force = self.trigger.is_set()
                self.trigger.clear()
                dt = self.app.now()
                day, prev, _ = pulse.dates(dt)
                focus = (
                    {x["code"] for x in self.desk.lock.get("chosen", [])}
                    | set(self.desk.lines.get("stocks", {}))
                    | set(self.app.ledger()["pos"])
                )
                keys = sorted(
                    self.app.codes(),
                    key=lambda k: (k not in focus, k not in self.desk.universe),
                )
                if feeds.active("CN", dt) or (day == str(dt.date()) and midday(dt)):
                    pause = 8 if midday(dt) else 2
                    await self.fill(c, keys, day, dt, True, force)
                await self.fill(c, keys, prev, dt, False, force)
                self.error = ""
            except Exception as e:
                self.error = type(e).__name__
                logging.getLogger(__name__).exception("capital retry")
            try:
                await asyncio.wait_for(self.trigger.wait(), timeout=pause)
            except asyncio.TimeoutError:
                pass
