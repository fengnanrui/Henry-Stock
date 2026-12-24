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


@pytest.mark.parametrize("m,minute", [("CN", 10), ("HK", 0)])
@pytest.mark.parametrize("mixed", [False, True])
def test_preopen_date_rollover_preserves_waitlist_until_regular_session(
    monkeypatch, m, minute, mixed
):
    now = tick(m).replace(hour=8, minute=10)
    basis, day = u.session(m, now)
    close = u.close_time(m, basis).astimezone(feeds.CN)
    prefix = "sh" if m == "CN" else "hk"
    start = 600000 if m == "CN" else 10000
    keys = [prefix + str(start + i) for i in range(7)]
    db = {"directory82-" + m: {"date": day, "keys": keys}}
    app = SimpleNamespace(get=db.get, put=db.__setitem__, now=lambda: now)
    scanner = u.Scanner(app)
    stamps = [close] * len(keys)

    async def batch(*args):
        return {k: quote(m, ts) | {"code": k} for k, ts in zip(keys, stamps)}

    monkeypatch.setattr(u, "quotes", batch)
    asyncio.run(scanner.scan(None, m))
    prior = scanner.results[m]
    assert prior["waiting"] == 2 and len(prior["plans"]) == 5
    locked = [p.copy() for p in prior["plans"]]
    now = now.replace(hour=9, minute=minute)
    stamps = [now] * len(keys)
    if mixed:
        stamps[-1] = close
    asyncio.run(scanner.scan(None, m))
    for view in (scanner.results[m], db["market82"][m]):
        assert view["waiting"] == 2 and view["plans"] == locked
        assert view["at"] == prior["at"] and view["nextUp"] == prior["nextUp"]
    assert not list(scanner.active_plans(now))

    now = now.replace(minute=30)
    stamps = [now] * len(keys)
    asyncio.run(scanner.scan(None, m))
    active = scanner.results[m]
    assert active["basis"] == day and active["at"] == now.isoformat()
    assert active["plans"] == locked and active["valid"] == len(keys)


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
    buy = quote(m, dt + timedelta(seconds=2), p["entry"]) | {"provider": "qq"}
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
    # A consumer sampling every two seconds can miss the first trigger.
    later = dt + timedelta(seconds=4)
    scanner.observe({key: quote(m, later, p["entry"] + 0.01)}, later)
    snapshot = u.Scanner(app).results[m]["plans"][0]
    assert snapshot["last"] != buy["px"]
    locked = {"seen": buy["stamp"], "last": buy["px"], "provider": "qq"}
    assert snapshot["triggerQuote"] == locked
    end = dt + timedelta(seconds=5)
    sell = quote(m, end, p[exit])
    scanner.observe({key: sell}, end)
    scanner.observe({key: sell}, end)
    alerts = app.logrows()
    assert len(alerts) == 2 and ("止盈" if exit == "target" else "止损") in alerts[0][2]
    assert "卖出观察" in alerts[0][2]
    restarted = u.Scanner(app)
    assert not list(restarted.active_plans(dt))
    assert restarted.results[m]["ended"][0]["triggerQuote"] == locked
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
        stamp = (
            dt
            if feeds.active("HK", dt)
            else (dt - timedelta(days=3)).replace(hour=16, minute=0)
        )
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


@pytest.fixture
def isolated(monkeypatch):
    import app

    db = sqlite3.connect(":memory:")
    db.executescript("""
        create table alerts(id integer primary key, day text,k text,stamp text,msg text,unique(day,k));
        create table settings(k text primary key,v text);
        create table evidence(id integer,level text);
    """)
    monkeypatch.setattr(app, "db", db)
    yield app
    db.close()


@pytest.mark.parametrize("m", SYMBOLS)
@pytest.mark.parametrize("bad", ["ahead", "empty", "closeOnly", "conflict"])
def test_live_provider_does_not_mask_eligible_plan_tick(isolated, m, bad):
    dt = tick(m)
    p = u.make_plan(u.screen(quote(m, dt)), DAY, dt)
    k = p["code"]
    isolated.put("market82", {m: dict(day=DAY, plans=[p])})
    scanner = u.Scanner(isolated)
    for side, px in (("triggered", p["entry"]), ("stop", p["stop"])):
        dt += timedelta(seconds=10)
        good = dict(quote(m, dt - timedelta(seconds=1), px), prev=9.8)
        other = dict(quote(m, dt, px), prev=9.8)
        if bad == "ahead":
            other["stamp"] = (dt + timedelta(seconds=1)).isoformat()
        elif bad == "empty":
            other["volume"] = 0
        else:
            other[bad] = True
        chosen = u.sources.select(
            {"sina": {k: good}, "lb": {k: other}}, dt, {m: True}, "lb"
        )
        scanner.observe(chosen, dt)
        scanner.observe(chosen, dt)
        assert chosen[k]["provider"] == "sina"
        latest = isolated.db.execute("select k from alerts order by id desc").fetchone()
        assert latest == (f"scan82-{k}-{side}",)
    assert len(isolated.logrows()) == 2


@pytest.mark.parametrize("m", SYMBOLS)
def test_restart_watermark_and_atomic_failure(m, isolated):
    app = isolated
    dt = tick(m)
    p = u.make_plan(u.screen(quote(m, dt)), DAY, dt)
    key = p["code"]
    app.put("market82", {m: dict(day=DAY, plans=[p])})
    s = u.Scanner(app)
    later = dt + timedelta(seconds=12)
    s.observe({key: quote(m, later)}, later)
    s = u.Scanner(app)
    s.observe({key: quote(m, later - timedelta(seconds=2), p["entry"])}, later)
    assert not app.logrows()
    app.db.execute(
        "create trigger interrupted before insert on alerts begin select raise(abort,'interrupted'); end"
    )
    t = later + timedelta(seconds=2)
    buy = {key: quote(m, t, p["entry"])}
    with pytest.raises(sqlite3.IntegrityError):
        s.observe(buy, t)
    assert s.results == app.get("market82")
    assert s.results[m]["plans"][0]["phase"] == "watch" and not app.logrows()
    app.db.execute("drop trigger interrupted")
    s.observe(buy, t)
    s = u.Scanner(app)
    t += timedelta(seconds=1)
    s.observe({key: quote(m, t, p["stop"])}, t)
    assert len(app.logrows()) == 2 and not s.results[m]["plans"]
    assert s.results[m]["ended"][0]["phase"] == "stop" and s.wakes[m].is_set()


@pytest.mark.parametrize(
    "m,prefix", [("CN", "sh60000"), ("HK", "hk0000"), ("US", "usXYZ")]
)
def test_rotate_slots_without_reentry_or_trigger_drift(
    monkeypatch, isolated, m, prefix
):
    app = isolated
    dt = tick(m)
    keys = [prefix + (chr(65 + i) if m == "US" else str(i)) for i in range(10)]
    app.put("directory82-" + m, dict(date=DAY, keys=keys))
    monkeypatch.setattr(app, "now", lambda: dt)
    s = u.Scanner(app)

    async def batch(c, group, status):
        return {k: dict(quote(m, dt), code=k) for k in group}

    monkeypatch.setattr(u, "quotes", batch)
    asyncio.run(s.scan(None, m))
    original = s.results[m]["plans"][0]
    dt += timedelta(seconds=5)
    s.observe(
        {
            k: dict(quote(m, dt, original["entry"] if k == keys[0] else 9), code=k)
            for k in keys[:5]
        },
        dt,
    )
    assert s.wakes[m].is_set()
    dt += timedelta(minutes=5)
    s = u.Scanner(app)
    asyncio.run(s.scan(None, m))
    r = s.results[m]
    assert [p["code"] for p in r["plans"]] == [keys[0], *keys[5:9]]
    assert r["plans"][0]["phase"] == "triggered"
    assert all(
        r["plans"][0][k] == original[k] for k in ("entry", "stop", "target", "created")
    )
    assert r["waiting"] == 1 and len(r["ended"]) == 4
    dt += timedelta(seconds=2)
    s.observe({k: dict(quote(m, dt, 9), code=k) for k in keys}, dt)
    asyncio.run(s.scan(None, m))
    assert [p["code"] for p in s.results[m]["plans"]] == [keys[-1]]
    assert len(s.results[m]["ended"]) == 9


@pytest.mark.parametrize(
    "m,prefix", [("CN", "sh60000"), ("HK", "hk0000"), ("US", "usXYZ")]
)
@pytest.mark.parametrize("initial", [4, 5])
def test_slot_freed_during_scan_requires_new_batch(
    monkeypatch, isolated, m, prefix, initial
):
    dt = tick(m)
    keys = [prefix + (chr(65 + i) if m == "US" else str(i)) for i in range(8)]
    isolated.put("directory82-" + m, dict(date=DAY, keys=keys))
    monkeypatch.setattr(isolated, "now", lambda: dt)
    scanner = u.Scanner(isolated)
    turn = 0

    async def batch(c, group, status):
        nonlocal dt, turn
        turn += 1
        rows = {k: dict(quote(m, dt), code=k) for k in group}
        if turn == 1:
            return {k: rows[k] for k in keys[:initial]}
        if turn == 2:
            # A high-ranking candidate has already been read before the exit.
            dt += timedelta(seconds=1)
            scanner.observe({keys[0]: dict(quote(m, dt, 9), code=keys[0])}, dt)
            dt += timedelta(seconds=1)
        else:
            rows[keys[-1]]["change"] = 7
        return rows

    monkeypatch.setattr(u, "quotes", batch)
    asyncio.run(scanner.scan(None, m))
    dt += timedelta(seconds=5)
    asyncio.run(scanner.scan(None, m))
    interim = scanner.results[m]
    assert scanner.wakes[m].is_set()
    assert interim["deferredSlots"] == 1 and interim["startedAt"] < interim["at"]
    assert [p["code"] for p in interim["plans"]] == keys[1:5]
    assert interim["ended"][0]["code"] == keys[0]
    scanner.wakes[m].clear()
    asyncio.run(scanner.scan(None, m))
    final = scanner.results[m]
    assert [p["code"] for p in final["plans"]] == keys[1:5] + [keys[-1]]
    assert final["plans"][:4] == interim["plans"]
    assert final["deferredSlots"] == 0
    assert not scanner.wakes[m].is_set()


@pytest.mark.parametrize("market", SYMBOLS)
def test_close_snapshot_required(market):
    dt = tick(market)
    closing = u.close_time(market, DAY).astimezone(feeds.CN)
    after = closing + timedelta(hours=2)
    assert u.reject(quote(market, dt), DAY, after) == "unclosed"
    assert not u.reject(quote(market, closing), DAY, after)
    late = quote(market, closing + timedelta(minutes=90))
    assert u.valid(late, DAY, after) == (market == "CN")


def test_early_close_and_next_day_migration(isolated):
    app = isolated
    dt = datetime.fromisoformat("2026-12-24T13:00").replace(tzinfo=feeds.NY)
    assert u.close_time("US", "2026-12-24") == dt
    day = "2026-12-28"
    stale = u.make_plan(u.screen(quote("US", dt - timedelta(hours=2))), day, dt)
    good = u.make_plan(u.screen(quote("US", dt)), day, dt)
    app.put("market82", {"US": dict(day=day, plans=[stale, good])})
    assert u.Scanner(app).results["US"]["plans"] == [good]


@pytest.mark.parametrize("m,minute", [("CN", 10), ("HK", 0)])
def test_preopen_rollover_repairs_missing_only(monkeypatch, m, minute):
    from unittest.mock import AsyncMock

    dt = tick(m).replace(hour=9, minute=minute)
    key, missing = SYMBOLS[m], "sh600000" if m == "CN" else "hk00005"
    row = quote(m, dt) | {"volume": 0, "amount": 0}
    monkeypatch.setattr(
        u.feeds, "quotes", lambda _, group: {key: row} if key in group else {}
    )
    alt = AsyncMock(return_value={})
    monkeypatch.setattr(u.sources, "pull", alt)
    status = {"asOf": dt.isoformat()}

    async def get():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(200))
        ) as c:
            return await u.quotes(c, [key, missing], status)

    assert asyncio.run(get()) == {key: row}
    assert alt.await_count == 1 and alt.await_args.args[2] == [missing]
    assert status.get("repair", 0) == 0


@pytest.mark.parametrize("age,recover", [(21, True), (1440, True), (1, False)])
def test_quality_repair(monkeypatch, age, recover):
    from unittest.mock import AsyncMock

    dt = tick("CN")
    key = SYMBOLS["CN"]
    monkeypatch.setattr(
        u.feeds, "quotes", lambda *a: {key: quote("CN", dt - timedelta(minutes=age))}
    )
    alt = AsyncMock(return_value={key: quote("CN", dt)})
    monkeypatch.setattr(u.sources, "pull", alt)
    status = {"asOf": dt.isoformat()}

    async def get():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(200))
        ) as c:
            return await u.quotes(c, [key], status)

    rows = asyncio.run(get())
    assert alt.await_count == int(recover) == status["secondary"]
    assert u.valid(rows[key], DAY, dt)


def test_mobile_delivery_and_backlog(isolated, monkeypatch):
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location(
        "handset", Path("android/src/main/python/handset.py")
    )
    handset = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(handset)
    app = isolated
    dt = tick("CN")
    monkeypatch.setattr(app, "now", lambda: dt)
    state = dict(last=0, pending=0)
    calls = []

    def push(i, text):
        calls.append((i, text))
        return len(calls) > 1

    callback = SimpleNamespace(push=push)
    for i in range(101):
        app.log(DAY, str(i), str(i), dt)
    assert [x[0] for x in asyncio.run(app.alert_page(100, 101))] == [101]
    assert len(asyncio.run(app.older_alerts(101))) == 100
    asyncio.run(handset.deliver(app, callback, state))
    assert app.get("alertDelivery") == dict(last=0, pending=101)
    state = app.get("alertDelivery")
    asyncio.run(handset.deliver(app, callback, state))
    asyncio.run(handset.deliver(app, callback, state))
    assert (
        state == dict(last=101, pending=0)
        and len(calls) == 2
        and "101 条" in calls[-1][1]
    )
    app.log(DAY, "scan82-usT-triggered", "buy", dt)
    app.log(DAY, "scan82-usT-stop", "sell", dt)
    asyncio.run(handset.deliver(app, callback, state))
    assert calls[-1] == (103, "sell") and len(calls) == 3


def test_old_intraday_batch_cannot_take_tomorrows_slots(monkeypatch, isolated):
    app = isolated
    t = tick("CN").replace(hour=15, minute=1)
    keys = [f"sh60000{i}" for i in range(10)]
    app.put("directory82-CN", dict(date=DAY, keys=keys))
    monkeypatch.setattr(app, "now", lambda: t)
    s = u.Scanner(app)
    stamp = tick("CN")

    async def batch(*args):
        return {
            k: dict(
                quote("CN", stamp),
                code=k,
                change=4 if (j < 5) == (stamp.hour < 15) else 0,
            )
            for j, k in enumerate(keys)
        }

    monkeypatch.setattr(u, "quotes", batch)
    asyncio.run(s.scan(None, "CN"))
    r = s.results["CN"]
    assert r["rejected"] == {"unclosed": 10} and not r["plans"]
    stamp = t.replace(minute=0)
    asyncio.run(s.scan(None, "CN"))
    r = s.results["CN"]
    assert r["day"] == "2026-12-22" and [p["code"] for p in r["plans"]] == keys[5:]


@pytest.mark.parametrize("day,hour", [(DAY, 16), ("2026-12-24", 12)])
def test_hk_waits_for_closing_auction_before_locking(monkeypatch, isolated, day, hour):
    app = isolated
    close = u.close_time("HK", day).astimezone(feeds.CN)
    assert close.hour == hour
    dt = close + timedelta(seconds=20)
    code = SYMBOLS["HK"]
    app.put("directory82-HK", dict(date=day, keys=[code]))
    monkeypatch.setattr(app, "now", lambda: dt)
    scanner = u.Scanner(app)
    calls = []

    async def batch(*args):
        calls.append(dt)
        return {code: quote("HK", dt)}

    monkeypatch.setattr(u, "quotes", batch)
    asyncio.run(scanner.scan(None, "HK"))
    assert not calls and not scanner.results.get("HK", {}).get("plans")
    assert 580 <= scanner.pace("HK") <= 585
    # An older build froze this slot on the provisional 16:00/12:00 quote.
    basis, target = u.session("HK", dt)
    seed = u.make_plan(u.screen(quote("HK", close)), target, dt)
    scanner.results["HK"] = dict(day=target, basis=basis, plans=[seed], ended=[])
    dt = close + timedelta(minutes=10, seconds=1)
    asyncio.run(scanner.scan(None, "HK"))
    assert calls == [dt]
    actual = scanner.results["HK"]["plans"][0]
    assert actual["stamp"] == actual["created"] == dt.isoformat()
    dt += timedelta(minutes=1)
    asyncio.run(scanner.scan(None, "HK"))
    assert scanner.results["HK"]["plans"] == [actual]


def test_gap_notice_deduplicates_and_excludes_closed_periods(isolated):
    app = isolated
    start = tick("CN").replace(hour=11, minute=8, second=42)
    end = start.replace(hour=15, minute=50)
    for _ in range(2):
        app.monitor_gap(start, end)
    assert len(app.logrows()) == 1
    msg = app.logrows()[0][2]
    assert all(s in msg for s in ["监测中断", "11:08", "15:50", "沪深京", "港股"])
    assert "美股" not in msg and "买入观察" not in msg
    app.monitor_gap(start, start + timedelta(seconds=10))
    app.monitor_gap(start.replace(hour=12), start.replace(hour=12, minute=59))
    app.monitor_gap(end.replace(hour=17), end.replace(hour=20))
    assert len(app.logrows()) == 1
    us = start.replace(hour=23)
    app.monitor_gap(us, us + timedelta(hours=2))
    assert len(app.logrows()) == 2 and "美股" in app.logrows()[0][2]


def test_live_poll_gap_outlasts_quote_freshness_on_hk_half_day(isolated):
    app = isolated
    start = datetime.fromisoformat("2026-12-24T11:54:58.277433+08:00")
    end = datetime.fromisoformat("2026-12-24T11:55:55.776922+08:00")
    app.monitor_gap(start, start + timedelta(seconds=30))
    app.monitor_gap(start.replace(hour=12), end.replace(hour=12))
    # A long wall-clock pause with only 20 seconds in the live session.
    app.monitor_gap(start.replace(minute=59, second=40), end.replace(hour=12))
    assert not app.logrows()
    for _ in range(2):
        app.monitor_gap(start, end)
    assert len(app.logrows()) == 1
    msg = app.logrows()[0][2]
    assert "港股" in msg and "沪深京" not in msg and "美股" not in msg
    assert "监测中断" in msg and "买入观察" not in msg and "卖出观察" not in msg


def test_poll_gap_counts_only_live_seconds_across_open(isolated):
    app = isolated
    start = datetime.fromisoformat("2026-12-24T09:29:48+08:00")
    app.monitor_gap(start, start + timedelta(seconds=40))
    assert not app.logrows()
    app.monitor_gap(start, start + timedelta(seconds=46))
    assert len(app.logrows()) == 1
    assert "沪深京、港股" in app.logrows()[0][2]


def test_hk_indicative_price_is_not_a_close():
    closing = u.close_time("HK", DAY).astimezone(feeds.CN)
    after = closing + timedelta(minutes=12)
    indicative = quote("HK", closing + timedelta(minutes=6))
    assert u.reject(indicative, DAY, after) == "unclosed"
    assert u.valid(quote("HK", closing + timedelta(minutes=9)), DAY, after)


def test_directory_invalid_success_response_falls_back():
    requests = []

    async def handler(request):
        url = request.url
        page = int(url.params.get("page", "0"))
        requests.append((url.host, page))
        if url.host.startswith("vip.") and page in (0, 3):
            return httpx.Response(200, text="<html>temporary error</html>")
        if not page:
            return httpx.Response(200, json="4000")
        return httpx.Response(200, json=[
            {"symbol": f"sh{600000 + i}"}
            for i in range((page - 1) * 100, page * 100)
        ])

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            assert len(await u.directory(client, "CN")) == 4000

    asyncio.run(run())
    assert [p for host, p in requests if host.startswith("money.")] == [0, 3]


def test_same_day_directory_revalidation(monkeypatch):
    dt = tick("CN")
    cache = {"date": DAY, "keys": ["sh600000"]}
    store = {"directory82-CN": cache}
    scanner = u.Scanner(SimpleNamespace(get=store.get, put=store.__setitem__, now=lambda: dt))
    attempts = []

    async def fetch(c, m):
        attempts.append(m)
        if len(attempts) == 1:
            raise httpx.ReadTimeout("timeout")
        return ["sh600000", "sz301639"]

    monkeypatch.setattr(u, "directory", fetch)
    asyncio.run(scanner.recheck_directory(None, "CN"))
    assert store["directory82-CN"] == cache and not scanner.wakes["CN"].is_set()
    asyncio.run(scanner.recheck_directory(None, "CN"))
    assert store["directory82-CN"]["keys"] == ["sh600000", "sz301639"]
    assert scanner.wakes["CN"].is_set()
    scanner.wakes["CN"].clear()
    asyncio.run(scanner.recheck_directory(None, "CN"))
    assert len(attempts) == 2 and not scanner.wakes["CN"].is_set()
    dt += timedelta(hours=3)
    asyncio.run(scanner.recheck_directory(None, "CN"))
    assert len(attempts) == 3 and not scanner.wakes["CN"].is_set()
