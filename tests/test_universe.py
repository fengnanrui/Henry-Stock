import asyncio
from datetime import datetime, timedelta
import sqlite3
from types import SimpleNamespace

import httpx
import pytest
import feeds
import universe as u

DAY = "2026-12-21"
SYMBOLS = {"CN": "bj920000", "US": "usBRK.B", "HK": "hk00700"}


def tick(m):
    return (
        datetime.fromisoformat(DAY + "T10:10")
        .replace(tzinfo=feeds.tz(m))
        .astimezone(feeds.CN)
    )


def quote(m, dt, px=10):
    return dict(
        code=SYMBOLS[m],
        market=m,
        px=px,
        name="测试",
        stamp=dt.astimezone(feeds.tz(m)).isoformat(),
        volume=12000,
        amount=2e8,
        hi=10.1,
        lo=9,
        change=4,
    )


@pytest.mark.parametrize("m", SYMBOLS)
@pytest.mark.parametrize("exit", ["target", "stop"])
def test_monitor_to_sqlite_alerts_and_restart(monkeypatch, m, exit):
    import app

    db = sqlite3.connect(":memory:")
    db.executescript(
        "create table alerts(id integer primary key, day text,k text,stamp text,msg text,unique(day,k)); create table settings(k text primary key,v text); create table evidence(id integer,level text)"
    )
    monkeypatch.setattr(app, "db", db)
    dt = tick(m)
    row = quote(m, dt)
    p = u.make_plan(u.screen(row), DAY, dt)
    scanner = u.Scanner(app)
    scanner.results = {m: dict(plans=[p])}
    key = p["code"]
    assert p["stop"] < p["entry"] < p["target"]
    assert list(scanner.active_plans(dt)) == [p]
    buy = quote(m, dt + timedelta(seconds=2), p["entry"])
    for bad in [
        dict(conflict=True),
        dict(closeOnly=True),
        dict(volume=0),
        dict(stamp=row["stamp"]),
    ]:
        scanner.observe({key: buy | bad}, dt + timedelta(seconds=2))
    scanner.observe({key: buy}, dt + timedelta(seconds=33))
    scanner.observe({key: buy}, dt)
    assert not app.logrows()
    scanner.observe({key: buy}, dt + timedelta(seconds=2))
    scanner = u.Scanner(app)
    scanner.observe({key: buy}, dt + timedelta(seconds=3))
    assert len(app.logrows()) == 1 and "买入观察" in app.logrows()[0][2]
    scanner.observe({key: buy | dict(px=p["stop"])}, dt + timedelta(seconds=4))
    assert len(app.logrows()) == 1
    end = dt + timedelta(seconds=5)
    sell = quote(m, end, p[exit])
    scanner.observe({key: sell}, end)
    scanner.observe({key: sell}, end)
    alerts = app.logrows()
    assert len(alerts) == 2 and ("止盈" if exit == "target" else "止损") in alerts[0][2]
    assert "卖出观察" in alerts[0][2]
    assert not list(u.Scanner(app).active_plans(dt))
    db.close()


def test_break_holiday_timezone_and_expiry():
    local = datetime.fromisoformat(DAY + "T12:15").replace(tzinfo=feeds.CN)
    assert u.session("US", local) == ("2026-12-18", DAY)
    assert u.session("CN", local) == (DAY, DAY)
    assert u.session("CN", local + timedelta(hours=3)) == (DAY, "2026-12-22")
    for m in ("CN", "HK"):
        p = u.make_plan(u.screen(quote(m, tick(m))), DAY, tick(m))
        assert not u.advance(p, quote(m, local, p["entry"]), local)
        tomorrow = tick(m) + timedelta(days=1)
        assert not u.advance(p, quote(m, tomorrow, p["entry"]), tomorrow)
        assert p["phase"] == "watch"
    friday = datetime.fromisoformat("2026-12-25T10:00").replace(tzinfo=feeds.NY)
    assert u.session("US", friday) == ("2026-12-24", "2026-12-28")


def test_directory_filters_and_excludes_illiquid_or_late():
    text = """Y|AAPL|Apple Common Stock|Q|Q|N|100|N|N||AAPL|N
Y|BRK.B|Common Class B|N| |N|1|N||BRK.B|BRK.B|N
Y|ZZZ|Test|Q|Q|N|1|Y|N|||N
Y|ZZX|ETF|Q|Q|Y|1|N|N|||N
Y|SPAC|Units, each consisting of one share and one warrant|Q|Q|N|1|N|N|||N"""
    assert u.us_codes(text) == ["usAAPL", "usBRK.B"]
    dt = tick("CN")
    row = quote("CN", dt)
    assert not u.valid(row, DAY, dt + timedelta(minutes=21))
    for bad in [
        dict(amount=0),
        dict(hi=9),
        dict(lo=11),
        dict(name="ST测试"),
        dict(upper=10.1),
    ]:
        assert not u.screen(row | bad)


def test_retry_secondary_and_partial_failure(monkeypatch):
    attempts = []

    async def fallback(c, k, keys):
        assert k == "sina" and len(attempts) == 2
        return {keys[0]: quote("HK", tick("HK"))}

    def run(req):
        attempts.append(req.url)
        return httpx.Response(503)

    async def scan():
        async with httpx.AsyncClient(transport=httpx.MockTransport(run)) as c:
            progress = {}
            rows = await u.quotes(c, ["hk00700", "hk00001"], progress)
            assert list(rows) == ["hk00700"] and progress == dict(
                read=1, retry=2, secondary=1
            )

    monkeypatch.setattr(u.sources, "pull", fallback)
    asyncio.run(scan())


def test_full_universe_no_watchlist_and_stable_trigger(monkeypatch):
    dt = tick("CN")
    codes = [f"sh{600000 + i}" for i in range(5500)]
    data = {}
    a = SimpleNamespace(get=data.get, put=data.__setitem__, now=lambda: dt)
    scanner = u.Scanner(a)

    async def directory(c, m):
        return codes

    async def rows(c, keys, status):
        assert keys == codes
        return {
            k: quote("CN", dt) | dict(code=k, change=4 if k == codes[-1] else 0)
            for k in keys
        }

    monkeypatch.setattr(u, "directory", directory)
    monkeypatch.setattr(u, "quotes", rows)
    asyncio.run(scanner.scan(None, "CN"))
    r = scanner.results["CN"]
    assert (
        r["read"] == r["total"] == 5500
        and r["count"] == 1
        and r["plans"][0]["code"] == codes[-1]
    )

    async def drop(*args):
        return {}

    monkeypatch.setattr(u, "quotes", drop)
    asyncio.run(scanner.scan(None, "CN"))
    result = scanner.results["CN"]
    assert (
        result["missing"] == 5500
        and not result["leaders"]
        and result["plans"] == r["plans"]
    )


def test_resume_rescans_even_when_monotonic_clock_was_suspended(monkeypatch):
    dt = tick("CN")
    a = SimpleNamespace(get=lambda k, d: d, now=lambda: dt)
    scanner = u.Scanner(a)
    attempts = 0
    waits = 0

    async def scan(c, m):
        nonlocal attempts
        attempts += 1
        scanner.results[m] = {"valid": 100}
        if attempts > 1:
            raise asyncio.CancelledError

    async def suspended(task, timeout):
        nonlocal dt, waits
        task.close()
        waits += 1
        if waits > 1:
            raise asyncio.CancelledError
        dt += timedelta(minutes=40)
        raise TimeoutError

    monkeypatch.setattr(scanner, "scan", scan)
    monkeypatch.setattr(asyncio, "wait_for", suspended)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(scanner.loop(None, "CN"))
    assert attempts == 2 and waits == 1


def test_scan_interrupted_by_sleep_keeps_last_plan(monkeypatch):
    dt = tick("CN")
    key = SYMBOLS["CN"]
    state = {
        "directory82-CN": dict(date=DAY, keys=[key]),
        "market82": {"CN": {"plans": [], "at": "before"}},
    }
    scanner = u.Scanner(
        SimpleNamespace(get=state.get, put=state.__setitem__, now=lambda: dt)
    )

    async def interrupted(*args):
        nonlocal dt
        rows = {key: quote("CN", dt)}
        dt += timedelta(minutes=40)
        return rows

    monkeypatch.setattr(u, "quotes", interrupted)
    asyncio.run(scanner.scan(None, "CN"))
    assert scanner.results["CN"]["at"] == "before"
    assert scanner.wakes["CN"].is_set()


@pytest.mark.parametrize("gap", ["missing", "cached"])
def test_persistent_gap_returns_to_the_regular_pace(monkeypatch, gap):
    dt = tick("CN")
    keys = [f"sh{600000 + i}" for i in range(4)]
    listed = DAY if gap == "missing" else "2026-12-18"
    state = {"directory82-CN": dict(date=listed, keys=keys)}
    scanner = u.Scanner(
        SimpleNamespace(get=state.get, put=state.__setitem__, now=lambda: dt)
    )
    absent = {keys[0]} if gap == "missing" else set()

    async def partial(c, group, status):
        return {k: quote("CN", dt) | dict(code=k) for k in group if k not in absent}

    async def offline(c, m):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(u, "quotes", partial)
    monkeypatch.setattr(u, "directory", offline)
    paces = []
    for _ in range(3):
        asyncio.run(scanner.scan(None, "CN"))
        paces.append(scanner.pace("CN"))
    # Two quick retries, then the same five minutes as a complete round.
    assert paces == [90, 90, 300] and scanner.results["CN"]["gapRounds"] == 3
    absent.add(keys[1])
    asyncio.run(scanner.scan(None, "CN"))
    assert scanner.pace("CN") == 90 and scanner.results["CN"]["gapRounds"] == 1
    absent.clear()
    state["directory82-CN"]["date"] = DAY
    asyncio.run(scanner.scan(None, "CN"))
    assert scanner.pace("CN") == 300 and scanner.results["CN"]["gapRounds"] == 0


def test_scan_attributes_excluded_quotes(monkeypatch):
    dt = tick("CN")
    keys = [f"sh{600000 + i}" for i in range(5)]
    state = {"directory82-CN": dict(date=DAY, keys=keys)}
    scanner = u.Scanner(
        SimpleNamespace(get=state.get, put=state.__setitem__, now=lambda: dt)
    )
    odd = {
        keys[1]: dict(stamp=(dt - timedelta(days=3)).isoformat()),
        keys[2]: dict(volume=0),
        keys[3]: dict(stamp=(dt - timedelta(minutes=21)).isoformat()),
        keys[4]: dict(stamp=(dt + timedelta(seconds=5)).isoformat()),
    }

    async def mixed(c, group, status):
        return {k: quote("CN", dt) | dict(code=k) | odd.get(k, {}) for k in group}

    monkeypatch.setattr(u, "quotes", mixed)
    asyncio.run(scanner.scan(None, "CN"))
    r = scanner.results["CN"]
    assert r["read"] == 5 and r["valid"] == 1
    assert r["rejected"] == dict(ahead=1, date=1, idle=1, stale=1)
    assert r["rejectedCodes"]["stale"] == [keys[3]]
    assert sum(r["rejected"].values()) == r["read"] - r["valid"]


def test_closed_gap_checks_all_missing_codes_and_resets_on_open(monkeypatch):
    dt = tick("HK").replace(hour=8)
    keys = [f"hk{i:05}" for i in range(1, 32)]
    state = {"directory82-HK": {"date": DAY, "keys": keys}}
    scanner = u.Scanner(
        SimpleNamespace(get=state.get, put=state.__setitem__, now=lambda: dt)
    )
    good = keys[-1]

    async def partial(*args):
        stamp = dt if feeds.active("HK", dt) else dt - timedelta(days=3)
        return {good: quote("HK", stamp) | {"code": good}}

    monkeypatch.setattr(u, "quotes", partial)
    for delay in [90, 90, 3600]:
        asyncio.run(scanner.scan(None, "HK"))
        assert scanner.pace("HK") == delay
    previous = scanner.results["HK"]["missingCodes"]
    good = keys[-2]
    asyncio.run(scanner.scan(None, "HK"))
    assert scanner.results["HK"]["missingCodes"] == previous
    assert scanner.results["HK"]["gapRounds"] == 1
    dt = tick("HK")
    asyncio.run(scanner.scan(None, "HK"))
    assert scanner.results["HK"]["gapRounds"] == 1


def test_conflicting_quote_only_has_one_exclusion_reason():
    dt = tick("US")
    row = quote("US", dt) | {"conflict": True, "volume": 0}
    assert u.reject(row, DAY, dt) == "conflict"
    assert not u.valid(row, DAY, dt)
