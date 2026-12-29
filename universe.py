"""Exchange directories, batched quotes and independent observation plans."""

import asyncio
import io
import logging
import math
import re
import time
import xml.etree.ElementTree as XML
import zipfile
from datetime import datetime, timedelta, timezone

import httpx
import feeds
import sources

MARKETS = {"CN": "沪深京", "HK": "港股", "US": "美股"}
US_CLOSE_WINDOW = timedelta(minutes=15)
HKEX = "https://www.hkex.com.hk/eng/services/trading/securities/securitieslists/ListOfSecurities.xlsx"
NASDAQ = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqtraded.txt"
SINA = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNode"
LOG = logging.getLogger(__name__)


def hk_codes(raw):
    codes = set()
    with zipfile.ZipFile(io.BytesIO(raw)) as z:

        def file(path):
            if z.getinfo(path).file_size > 50_000_000:
                raise ValueError("oversized spreadsheet")
            return z.open(path)

        with file("xl/sharedStrings.xml") as f:
            shared = ["".join(x.itertext()) for x in XML.parse(f).getroot()]
        with file("xl/worksheets/sheet1.xml") as f:
            for _, row in XML.iterparse(f):
                if not row.tag.endswith("}row"):
                    continue
                fields = {}
                for cell in row[:4]:
                    v = "".join(cell.itertext())
                    fields[cell.get("r", "")[:1]] = (
                        shared[int(v)] if cell.get("t") == "s" else v
                    )
                code = fields.get("A", "").strip()
                if fields.get("C") == "Equity" and re.fullmatch(r"[0-9]{1,5}", code):
                    codes.add("hk" + code.zfill(5))
                row.clear()
    return sorted(codes)


def us_codes(text):
    codes = set()
    for line in text.splitlines():
        a = line.split("|")
        if len(a) < 10 or a[0] != "Y" or a[5] != "N" or a[7] != "N":
            continue
        if re.search(
            r"\b(warrants?|rights?|preferred|debentures?|notes?|bonds?|units?(?=[.,]?$| (?:each|consisting|comprising)))\b",
            a[2].strip(),
            re.I,
        ):
            continue
        if re.fullmatch(r"[A-Z]{1,6}(?:\.[A-Z])?", a[1]):
            codes.add("us" + a[1])
    return sorted(codes)


async def directory(client, m):
    async def read(url, parse=None):
        for n in range(2):
            try:
                target = (
                    url.replace(
                        "vip.stock.finance.sina.com.cn", "money.finance.sina.com.cn"
                    )
                    if n
                    else url
                )
                r = await client.get(target, timeout=9)
                r.raise_for_status()
                if len(r.content) > 5_000_000:
                    raise ValueError("directory size")
                return parse(r) if parse else r
            except (httpx.HTTPError, ValueError):
                if n:
                    raise
                await asyncio.sleep(0.45)

    if m == "HK":
        keys = await asyncio.to_thread(hk_codes, (await read(HKEX)).content)
    elif m == "US":
        keys = us_codes((await read(NASDAQ)).text)
    else:
        def count(r):
            raw = r.json()
            if not str(raw).isdigit() or not 1 <= int(raw) <= 15000:
                raise ValueError("invalid total")
            return int(raw)

        total = await read(SINA + "StockCount?node=hs_a", count)
        codes = set()

        async def part(i):
            url = SINA + f"Data?num=100&sort=symbol&asc=1&node=hs_a&page={i}"
            return await read(url, lambda r: symbols(r, min(100, total - 100 * (i - 1))))

        def symbols(r, expected):
            rows = r.json()
            if not isinstance(rows, list):
                raise ValueError("invalid directory page")
            group = {
                x["symbol"]
                for x in rows
                if isinstance(x, dict)
                and re.fullmatch(
                    r"(?:sh6|sz[03]|bj[489])[0-9]{5}", str(x.get("symbol"))
                )
            }
            if len(group) != expected:
                raise ValueError("incomplete directory page")
            return group

        # Sort by immutable symbol, never by an intraday price or gain.
        for i in range(1, math.ceil(total / 100) + 1, 3):
            for group in await asyncio.gather(
                *(part(j) for j in range(i, min(i + 3, math.ceil(total / 100) + 1)))
            ):
                codes.update(group)
            await asyncio.sleep(0.15)
        if len(codes) != total:
            raise ValueError(f"directory incomplete {len(codes)}/{total}")
        keys = sorted(codes)
    if len(keys) < {"HK": 1000, "US": 3000, "CN": 4000}[m]:
        raise ValueError("truncated directory")
    return keys


def session(m, dt):
    """Quote session and plan deadline in exchange time, including holidays."""
    local = dt.astimezone(feeds.tz(m))
    cal = feeds.calendar(m)
    day = cal.date_to_session(str(local.date()), direction="next")
    today = day.date() == local.date()
    after = today and dt >= cal.session_close(day)
    started = today and (local.hour, local.minute) >= (9, 30)
    basis = day if started else cal.previous_session(day)
    target = cal.next_session(day) if after else day
    return str(basis.date()), str(target.date())


def close_time(m, basis):
    cal = feeds.calendar(m)
    return cal.session_close(cal.date_to_session(basis))


def asian_preopen(m, basis, target, dt):
    # Feeds may switch to today's date even before the auction starts.
    return (
        m in ("CN", "HK")
        and basis != target
        and target == str(dt.astimezone(feeds.tz(m)).date())
    )


def lunch_break(m, dt):
    # The HK noon half-day close is not a trading break.
    minute = dt.astimezone(timezone.utc).replace(second=0, microsecond=0)
    return m in ("CN", "HK") and feeds.calendar(m).is_break_minute(minute)


def closing_quote(m, stamp, close):
    # Mainland snapshots often carry a 16:15 or 16:30 publication stamp.
    # Never accept a prior intraday print or an extended-hours US price.
    published = datetime.fromisoformat(stamp)
    lag = (published - close).total_seconds()
    # HK quotes during order entry can be indicative. The final match
    # cannot start until eight minutes after continuous trading ends.
    if m == "HK" and 60 <= lag < 480:
        return False
    return 0 <= lag <= (7200 if m == "CN" else 900)


def reject(row, basis, dt, opened=None, close=None):
    """Return one reason per received quote so coverage totals reconcile."""
    if not row or row["stamp"][:10] != basis:
        return "date"
    if row.get("conflict"):
        return "conflict"
    ts = datetime.fromisoformat(row["stamp"])
    age = (dt - ts).total_seconds()
    if age < 0:
        return "ahead"
    if not (row["volume"] or 0) > 0 or not (row["amount"] or 0) > 0:
        return "idle"
    # A delayed snapshot can be used for ranking, never for a live alert.
    if opened is None:
        opened = feeds.active(row["market"], dt)
    if not opened:
        if close is None:
            close = close_time(row["market"], basis)
        if dt >= close:
            if not closing_quote(row["market"], row["stamp"], close):
                return "unclosed"
            return None
    if age > 1200:
        return "stale"


def valid(row, basis, dt, opened=None):
    return reject(row, basis, dt, opened) is None


def screen(row):
    m = row["market"]
    gain = row["change"]
    price = row["px"]
    hi, lo = row.get("hi"), row.get("lo")
    amount = row["amount"] * (10000 if m == "CN" else 1)
    if not (
        1 <= gain < 9
        and hi
        and lo
        and hi >= price > lo > 0
        and price >= 1
        and amount >= {"CN": 100_000_000, "HK": 30_000_000, "US": 50_000_000}[m]
    ):
        return
    if row.get("upper") and hi * 1.001 > row["upper"]:
        return
    if m == "CN" and ("ST" in row["name"].upper() or "退" in row["name"]):
        return
    strength = (price - lo) / (hi - lo)
    if strength < 0.65:
        return
    score = round(
        40 * strength
        + 30 * min(1, gain / 6)
        + 30 * min(1, math.log10(amount / 1e7) / 3),
        2,
    )
    return dict(
        code=row["code"],
        name=row["name"][:40],
        stamp=row["stamp"],
        px=price,
        change=gain,
        amount=round(amount / 1e8, 2),
        strength=round(strength * 100),
        hi=hi,
        lo=lo,
        score=score,
    )


async def quotes(client, keys, progress):
    rows = {}
    started = time.monotonic()

    async def batch(group):
        symbols = ["r_" + k if k.startswith("hk") else k for k in group]
        try:
            r = await client.get(
                "https://qt.gtimg.cn/q=" + ",".join(symbols), timeout=6
            )
            r.raise_for_status()
            raw = r.content.decode("gb18030", "replace").replace("v_r_hk", "v_hk")
            rows.update(feeds.quotes(raw, set(group)))
        except (httpx.HTTPError, ValueError):
            pass

    async def run(todo, size):
        for i in range(0, len(todo), size * 2):
            await asyncio.gather(
                *(
                    batch(todo[j : j + size])
                    for j in range(i, min(len(todo), i + size * 2), size)
                )
            )
            progress["read"] = len(rows)
            await asyncio.sleep(0.20)

    await run(keys, 160)
    missing = [k for k in keys if k not in rows]
    progress["retry"] = len(missing)
    if missing:
        await run(missing, 80)
    # The second provider uses different symbols and batch limits.
    remaining = [k for k in missing if k not in rows]
    before = len(rows)
    now = (
        datetime.fromisoformat(progress["asOf"])
        if "asOf" in progress
        else datetime.now(feeds.CN)
    )
    m = feeds.market(keys[0]) if keys else None
    if not m:
        progress["secondary"] = 0
        return rows
    basis, target = session(m, now)
    opened = feeds.active(m, now)
    close = close_time(m, basis)
    refill_after = (
        datetime.fromisoformat(progress["refillAfter"])
        if progress.get("refillAfter")
        else None
    )

    def reason(row):
        current = (
            now + timedelta(seconds=time.monotonic() - started)
            if "asOf" in progress
            else datetime.now(feeds.CN)
        )
        result = reject(row, basis, current, opened, close)
        if not result and refill_after:
            # Only the targeted refill batch needs a post-exit live print.
            # An otherwise rankable primary snapshot can still predate the exit.
            stamp = datetime.fromisoformat(row["stamp"])
            if (
                row.get("closeOnly")
                or stamp < refill_floor(refill_after, current)
                or not feeds.active(m, stamp)
            ):
                return "stale"
        return result

    # Keep missing codes first. Don't retry suspended stocks or erase conflicts.
    # A current auction print is not a missing prior close. Keep the
    # matched-level inputs for V1 instead of replacing them with a retry.
    preopen = asian_preopen(m, basis, target, now)
    paused = lunch_break(m, now)
    repair = [
        k
        for k, r in rows.items()
        if not paused
        and not (preopen and r.get("stamp", "")[:10] == target)
        and reason(r) in ("date", "stale", "unclosed")
    ]
    if repair:
        progress["repair"] = len(repair)
        remaining.extend(repair)
    recovered = 0
    # Reserve time for ranking when a whole provider is delayed.
    deadline = time.monotonic() + 45
    for i in range(0, len(remaining), 100):
        if time.monotonic() >= deadline:
            progress["deferred"] = len(remaining) - i
            break
        try:
            more = await sources.pull(client, "sina", remaining[i : i + 100])
        except (httpx.HTTPError, TimeoutError, OSError, ValueError):
            more = {}
        for k in remaining[i : i + 100]:
            row = more.get(k)
            if not row or row.get("code") != k or row.get("market") != m:
                continue
            if (k in rows or refill_after) and reason(row) is not None:
                continue
            if k in rows:
                recovered += 1
            rows[k] = row
        progress["read"] = len(rows)
        await asyncio.sleep(0.2)
    progress["secondary"] = len(rows) - before + recovered
    if recovered:
        progress["recovered"] = recovered
    return rows


def refill_floor(exit_time, now):
    # A scan may start after the exit but return a cached pre-exit daily high.
    return max(exit_time, now - timedelta(seconds=30))


async def recheck_refills(client, rows, held, market, day, clock, exit_time):
    """Recheck a small batch of stale contenders before ranking and locking."""
    now = clock()
    if not feeds.active(market, now):
        return 0
    floor = refill_floor(exit_time, now)
    pending = []
    for k, row in rows.items():
        if k in held or not valid(row, day, now, True):
            continue
        if datetime.fromisoformat(row["stamp"]) < floor and (candidate := screen(row)):
            pending.append(candidate)
    pending.sort(key=lambda x: (-x["score"], x["code"]))
    keys = [x["code"] for x in pending[:10]]
    if not keys:
        return 0
    try:
        async with asyncio.timeout(6):
            latest = await quotes(
                client, keys, {"asOf": now.isoformat(), "refillAfter": floor.isoformat()}
            )
    except (TimeoutError, httpx.HTTPError, OSError):
        latest = {}
    received = clock()
    floor = refill_floor(exit_time, received)
    for k in keys:
        row = latest.get(k)
        if (
            row
            and row.get("code") == k
            and row.get("market") == market
            and not row.get("closeOnly")
            and valid(row, day, received, True)
            and (stamp := datetime.fromisoformat(row["stamp"])) >= floor
            and feeds.active(market, stamp)
        ):
            # Re-screen even if the new price no longer qualifies.
            rows[k] = row
    return len(keys)


def make_plan(row, day, dt):
    # Observation thresholds only, not tick-rounded executable orders.
    entry = math.ceil(row["hi"] * 1.001 * 1000) / 1000
    risk = max(0.015, min(0.04, (row["hi"] - row["lo"]) / entry / 2))
    return dict(
        **row,
        day=day,
        created=dt.isoformat(),
        entry=entry,
        stop=round(entry * (1 - risk), 3),
        target=round(entry * (1 + 2 * risk), 3),
        phase="watch",
        last=None,
        seen=None,
    )


def fill_slots(active, ended, ranked, day, dt, deferred=0):
    """Keep today's locks and allocate only vacancies predating this batch."""
    plans = list(active)
    held = {p["code"] for p in plans + ended}
    for row in ranked:
        if len(plans) >= 5 - deferred:
            break
        if row["code"] not in held:
            plans.append(make_plan(row, day, dt))
            held.add(row["code"])
    return plans, [row for row in ranked if row["code"] not in held]


def advance(p, r, dt):
    """Only a later, fresh regular-session quote may change the plan state."""
    m = feeds.market(p["code"])
    if (
        not r
        or r.get("code") != p["code"]
        or r.get("conflict")
        or r.get("closeOnly")
        or not (r.get("volume") or 0) > 0
    ):
        return
    stamp = datetime.fromisoformat(r["stamp"])
    if (
        not stamp.tzinfo
        or not 0 <= (dt - stamp).total_seconds() <= 30
        or stamp <= datetime.fromisoformat(p["created"])
        or stamp.astimezone(feeds.tz(m)).date().isoformat() != p["day"]
        or not feeds.active(m, dt)
        or not feeds.active(m, stamp)
        or (p["seen"] and stamp <= datetime.fromisoformat(p["seen"]))
    ):
        return
    px = r["px"]
    if not 0 < px < 1e8:
        return
    p.update(last=px, seen=r["stamp"], provider=r.get("provider", ""))
    if p["phase"] == "watch":
        if px <= p["stop"] or px >= p["target"]:
            p["phase"] = "invalid"
        elif px >= p["entry"]:
            p["phase"] = "triggered"
            # Preserve the actual trigger even when the next poll sees a
            # later quote or the exit. This is committed with the alert.
            p["triggerQuote"] = {k: p[k] for k in ("seen", "last", "provider")}
            return "买入观察 · 突破"
    elif p["phase"] == "triggered":
        if px <= p["stop"] or px >= p["target"]:
            p["phase"] = "stop" if px <= p["stop"] else "target"
            return "卖出观察 · 止损" if p["phase"] == "stop" else "卖出观察 · 止盈"


def directory_period(m, dt):
    local = dt.astimezone(feeds.tz(m))
    clock = local.hour * 100 + local.minute
    return sum(clock >= start for start in (800, 930, 1200))


class Scanner:
    def __init__(self, app):
        self.app = app
        self.results = app.get("market82", {})
        # Upgrade the previous in-place list before the first poll, including
        # when the directory is temporarily unavailable on restart.
        for market, record in self.results.items():
            if "ended" in record:
                continue
            live, ended = [], []
            for plan in record.get("plans", []):
                if plan["phase"] not in ("watch", "triggered"):
                    ended.append(plan)
                elif (
                    plan["phase"] == "watch"
                    and plan.get("stamp", "")[:10] < plan["day"]
                ):
                    try:
                        basis = str(
                            feeds.calendar(market).previous_session(plan["day"]).date()
                        )
                        confirmed = plan.get("stamp", "")[
                            :10
                        ] == basis and closing_quote(
                            market, plan["stamp"], close_time(market, basis)
                        )
                    except (ValueError, IndexError):
                        confirmed = False
                    if confirmed:
                        live.append(plan)
                else:
                    live.append(plan)
            record.update(plans=live, ended=ended)
        self.progress = {}
        self.errors = {}
        self.wakes = {m: asyncio.Event() for m in MARKETS}
        self.revision = 0
        self.requested = {}
        self.gaps = {}
        self.close_resume = {}

    def view(self):
        return dict(
            rev=self.revision,
            closingWait={
                m: until.astimezone(feeds.CN).isoformat()
                for m, until in self.close_resume.items()
            },
            markets=self.results,
            progress=self.progress,
            errors=self.errors,
        )

    def request(self, m):
        if (
            m not in MARKETS
            or m in self.progress
            or time.monotonic() - self.requested.get(m, -60) < 30
        ):
            return False
        self.requested[m] = time.monotonic()
        self.wakes[m].set()
        return True

    async def recheck_directory(self, c, m):
        # A valid pre-open list can still predate a new listing. Refresh in
        # parallel with quote monitoring and keep the last complete list on errors.
        dt = self.app.now()
        day = str(dt.astimezone(feeds.tz(m)).date())
        key = "directory82-" + m
        old = self.app.get(key, {})
        period = directory_period(m, dt)
        if old.get("date") != day or not period or old.get("period") == period:
            return
        try:
            async with asyncio.timeout(120):
                keys = await directory(c, m)
            if str(self.app.now().astimezone(feeds.tz(m)).date()) != day:
                return
            self.app.put(key, dict(date=day, keys=keys, period=period))
            if keys != old["keys"]:
                self.wakes[m].set()
        except Exception:
            LOG.warning("directory recheck failed for %s, retaining complete list", m)

    async def scan(self, c, m):
        dt = self.app.now()
        basis, target = session(m, dt)
        self.close_resume.pop(m, None)
        paused = lunch_break(m, dt)
        prior_result = self.results.get(m, {})
        keep = (
            prior_result.get("day") == target
            and prior_result.get("basis") == basis
            and prior_result.get("valid")
        )
        dual = getattr(self.app, "dual", None) if m == "CN" else None
        if paused and keep and (dual is None or dual.rows):
            # The morning list remains valid for display. A cold V1 engine
            # may still need a single snapshot to prepare its daily inputs.
            return
        if basis != target and m in ("HK", "US"):
            # The HK auction and US closing prints arrive after the session
            # boundary. Don't lock a top five from only the first publishers.
            wait = timedelta(minutes=10) if m == "HK" else US_CLOSE_WINDOW
            resume = close_time(m, basis) + wait
            if dt < resume:
                self.close_resume[m] = resume
                self.revision += 1
                return
        local_day = str(dt.astimezone(feeds.tz(m)).date())
        status = self.progress[m] = dict(read=0, total=0)
        self.revision += 1
        cache = self.app.get("directory82-" + m, {})
        if cache.get("date") != local_day:
            try:
                keys = await directory(c, m)
                cache = dict(date=local_day, keys=keys, period=directory_period(m, dt))
                self.app.put("directory82-" + m, cache)
            except Exception:
                if not cache.get("keys"):
                    raise
                LOG.warning("using cached directory %s", m)
        keys = cache["keys"]
        status["total"] = len(keys)
        quote_start = self.app.now()
        status["asOf"] = quote_start.isoformat()
        previous = self.results.get(m, {})
        active_at_start = {
            p["code"]
            for p in previous.get("plans", [])
            if p["day"] == target and p["phase"] in ("watch", "triggered")
        }
        ended_at_start = [p for p in previous.get("ended", []) if p["day"] == target]
        exit_time = None
        if basis == target and len(active_at_start) < 5:
            exit_time = max(
                (
                    datetime.fromisoformat(p["seen"])
                    for p in ended_at_start
                    if p.get("seen")
                ),
                default=None,
            )
        held = active_at_start | {p["code"] for p in ended_at_start}
        checked = 0

        async with asyncio.timeout(180):
            rows = await quotes(c, keys, status)
            if exit_time:
                checked = await recheck_refills(
                    c, rows, held, m, basis, self.app.now, exit_time
                )
        now = self.app.now()
        # The event loop's timeout may stop during system sleep on macOS.
        # Discard a split batch instead of mixing pre-sleep and new quotes.
        elapsed = now.timestamp() - quote_start.timestamp()
        on_break = lunch_break(m, now)
        if (
            not 0 <= elapsed <= 180
            or session(m, now) != (basis, target)
            or (paused and not on_break)
        ):
            self.wakes[m].set()
            return
        # Let the NAS audit sample existing rows for exited plans as well.
        # An unavailable audit must never delay a trading decision or its log.
        if observer := getattr(self.app, "audit_quotes", None):
            try:
                observer(m, basis, rows, now)
            except Exception:
                LOG.exception("quote audit %s", m)
        if dual is not None:
            dual.observe(rows, basis, now, len(keys), paused=on_break)
        if on_break and keep:
            return
        opened = feeds.active(m, now)
        close = close_time(m, basis)
        good, rejected, samples = [], {}, {}
        for code, row in rows.items():
            reason = reject(row, basis, now, opened, close)
            if reason is None:
                good.append(row)
            else:
                rejected[reason] = rejected.get(reason, 0) + 1
                if rejected[reason] <= 5:
                    samples.setdefault(reason, []).append(code)
        previous = self.results.get(m, {})
        if (
            asian_preopen(m, basis, target, now)
            and previous.get("day") == target
            and previous.get("basis") == basis
            and previous.get("valid")
            and any(r.get("stamp", "")[:10] == target for r in rows.values())
        ):
            # Preserve the confirmed closing ranking until the regular session.
            # The auction observations above never create or displace a plan.
            self.errors.pop(m, None)
            return
        ranked = sorted(
            [s for x in good if (s := screen(x))],
            key=lambda x: (-x["score"], x["code"]),
        )
        pending = 0
        floor = None
        if exit_time:
            floor = refill_floor(exit_time, now)
            eligible = [
                x
                for x in ranked
                if x["code"] in held
                or (
                    not rows[x["code"]].get("closeOnly")
                    and (stamp := datetime.fromisoformat(x["stamp"])) >= floor
                    and feeds.active(m, stamp)
                )
            ]
            pending = len(ranked) - len(eligible)
            ranked = eligible
        old = self.results.get(m, {})
        # Lock active thresholds, not empty slots. Keep completed names out
        # of the same session even when the leaderboard rotates back.
        prior = [p for p in old.get("plans", []) if p["day"] == target]
        ended = list(old.get("ended", [])) if old.get("day") == target else []
        us_close = m == "US" and basis != target
        # Untraded names need no closing print. When unresolved quotes still
        # outnumber confirmed ones, hold off and retry instead of freezing.
        unsettled = us_close and len(good) * 2 < len(keys) - rejected.get("idle", 0)
        if (
            us_close
            and not unsettled
            and not ended
            and prior
            and len(ranked) >= len(prior)
            and all(
                p["phase"] == "watch"
                and not p.get("seen")
                and p["stamp"][:10] == basis
                and close
                <= datetime.fromisoformat(p["created"])
                < close + US_CLOSE_WINDOW
                for p in prior
            )
        ):
            # One-time migration of pre-open seeds produced inside the old
            # publication window. Never reprice plans once monitoring starts.
            prior = []
        plans = []
        for p in prior:
            if p["phase"] not in ("watch", "triggered"):
                ended.append(p)
            elif (
                target != basis
                and p["phase"] == "watch"
                and (
                    not closing_quote(m, p["stamp"], close)
                    or (
                        m == "HK"
                        and not p.get("seen")
                        and datetime.fromisoformat(p["created"])
                        < close + timedelta(minutes=10)
                    )
                )
            ):
                # Discard unconfirmed next-day seeds from earlier builds.
                continue
            else:
                plans.append(p)
        # observe() can retire plans while a batch is fetching. This batch
        # may already have sampled the replacement before the vacancy existed.
        # Fill only earlier vacancies; the exit wakes a fresh scan for the rest.
        deferred = sum(p["code"] in active_at_start for p in ended)
        if on_break:
            # Cold start: rank available morning quotes, but leave any
            # vacancy for the first fresh afternoon scan.
            deferred = 5 - len(plans)
        plans, waiting = fill_slots(
            plans, ended, ranked, target, now, 5 if unsettled else deferred
        )
        refill_exit = exit_time.isoformat() if exit_time else None
        refill_rounds = 0
        if pending and len(plans) < 5:
            refill_rounds = 1
            if old.get("refillExit") == refill_exit:
                refill_rounds += old.get("refillRounds", 0)
        missing = set(keys) - rows.keys()
        cached = cache["date"] != local_day
        # Compare the entire gap, not just the first 25 codes shown in the UI.
        gap = (basis, target, opened, cache["date"], frozenset(missing), unsettled)
        rounds = 0
        if missing or cached or unsettled:
            rounds = 1
            if self.gaps.get(m) == gap:
                rounds += old.get("gapRounds", 0)
        self.gaps[m] = gap
        result = dict(
            at=now.isoformat(),
            closingPending=unsettled,
            startedAt=quote_start.isoformat(),
            deferredSlots=deferred,
            refillAfter=floor.isoformat() if floor else None,
            refillExit=refill_exit,
            refillRounds=refill_rounds,
            refillChecked=checked,
            refillPending=pending,
            day=target,
            basis=basis,
            directory=cache["date"],
            cached=cached,
            gapRounds=rounds,
            rejected=rejected,
            rejectedCodes=samples,
            total=len(keys),
            read=len(rows),
            missing=len(missing),
            missingCodes=sorted(missing)[:25],
            retry=status.get("retry", 0),
            secondary=status.get("secondary", 0),
            valid=len(good),
            count=len(ranked),
            leaders=ranked[:10],
            plans=plans,
            ended=ended,
            waiting=len(waiting),
            nextUp=waiting[:5],
            repair=status.get("repair", 0),
            recovered=status.get("recovered", 0),
            deferred=status.get("deferred", 0),
        )
        # Previously closed names can occupy the entire visible leaderboard.
        # Retain the ranking through the last new lock for independent replay.
        beyond = {
            p["code"] for p in plans if p.get("created") == result["at"]
        } - {r["code"] for r in result["leaders"]}
        if beyond:
            tail = result["rankTail"] = []
            for row in ranked[10:]:
                tail.append({k: row[k] for k in ("code", "score", "stamp", "hi", "lo")})
                beyond.discard(row["code"])
                if not beyond:
                    break
        updated = self.results | {m: result}
        self.app.put("market82", updated)
        self.results = updated
        self.errors.pop(m, None)

    def pace(self, m):
        if m in self.close_resume:
            return max(1, (self.close_resume[m] - self.app.now()).total_seconds())
        if lunch_break(m, self.app.now()):
            # loop() also wakes on the exchange's transition back to open.
            return 3600
        r = self.results.get(m, {})
        if r.get("closingPending"):
            return 90 if r.get("gapRounds", 0) < 3 else 3600
        retries = r.get("refillRounds", 0)
        if retries and feeds.active(m, self.app.now()):
            return 30 if retries <= 2 else 90 if retries == 3 else 300
        if not r.get("valid"):
            return 90
        if (r.get("missing") or r.get("cached")) and r.get("gapRounds", 0) < 3:
            return 90
        return 300 if feeds.active(m, self.app.now()) else 3600

    async def loop(self, c, m):
        trigger = self.wakes[m]
        recheck = None
        try:
            while True:
                trigger.clear()
                delay = 90
                try:
                    if recheck is None or recheck.done():
                        recheck = asyncio.create_task(self.recheck_directory(c, m))
                    await self.scan(c, m)
                    delay = self.pace(m)
                except Exception as e:
                    self.errors[m] = "本轮失败，保留上轮记录 · " + type(e).__name__
                    LOG.exception("market scan %s", m)
                finally:
                    self.progress.pop(m, None)
                    self.revision += 1
                deadline = time.monotonic() + delay
                finished = self.app.now()
                opened = feeds.active(m, finished)
                while not trigger.is_set() and time.monotonic() < deadline:
                    try:
                        await asyncio.wait_for(
                            trigger.wait(), min(15, deadline - time.monotonic())
                        )
                    except TimeoutError:
                        pass
                    now = self.app.now()
                    # Use elapsed wall time as a second deadline across suspend.
                    if (
                        now.timestamp() - finished.timestamp() >= delay
                        or opened != feeds.active(m, now)
                    ):
                        break
        finally:
            if recheck is not None:
                recheck.cancel()
                await asyncio.gather(recheck, return_exceptions=True)
            self.progress.pop(m, None)

    def active_plans(self, dt):
        for m, record in self.results.items():
            if not feeds.active(m, dt):
                continue
            day = str(dt.astimezone(feeds.tz(m)).date())
            for p in record["plans"]:
                if p["day"] == day and p["phase"] in ("watch", "triggered"):
                    yield p

    def observe(self, rows, dt):
        changes = {}
        events = []
        wake = set()
        for original in self.active_plans(dt):
            plan = original.copy()
            key = plan["code"]
            signal = advance(plan, rows.get(key), dt)
            if plan == original:
                continue
            market = feeds.market(key)
            changes.setdefault(market, {})[key] = plan
            if signal:
                msg = f"{MARKETS[market]} · {plan['name']} {key} · {signal} {plan['last']} · 止损 {plan['stop']} / 目标 {plan['target']} · 模拟计划"
                events.append(
                    (
                        plan["day"],
                        "scan82-" + key + "-" + plan["phase"],
                        dt.strftime("%m-%d %H:%M:%S"),
                        msg,
                    )
                )
        if not changes:
            return
        updated = self.results.copy()
        for m, updates in changes.items():
            record = self.results[m]
            plans = []
            ended = list(record.get("ended", []))
            for p in record["plans"]:
                p = updates.get(p["code"], p)
                if p["phase"] in ("watch", "triggered"):
                    plans.append(p)
                else:
                    ended.append(p)
                    wake.add(m)
            updated[m] = dict(record, plans=plans, ended=ended)
        self.app.commit_scan(updated, events)
        self.results = updated
        self.revision += 1
        for m in wake:
            self.wakes[m].set()
