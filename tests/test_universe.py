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
