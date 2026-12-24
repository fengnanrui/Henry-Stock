"""A lunch break must not empty the morning list or advance observation plans."""
import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

import dual
import feeds
import universe as u


def at(time):
    return datetime.fromisoformat("2026-12-23T" + time).replace(tzinfo=feeds.CN)


def book(monkeypatch, market):
    prefix = "sh60000" if market == "CN" else "hk0000"
    keys = [prefix + str(i) for i in range(1, 8)]
    state = {"directory82-" + market: dict(date="2026-12-23", keys=keys)}
    clock = SimpleNamespace(now=at("11:29:45"))
    app = SimpleNamespace(get=state.get, put=state.__setitem__, now=lambda: clock.now)
    if market == "CN":
        app.dual = dual.Engine(app)
    scanner = u.Scanner(app)
    requests = []

    async def batch(*args):
        requests.append(clock.now)
        return {
            k: dict(
                code=k,
                market=market,
                name=k,
                px=10,
                volume=10000,
                amount=2e8,
                hi=10.1,
                lo=9,
                change=4,
                stamp=clock.now.isoformat(),
            )
            for k in keys
        }

    monkeypatch.setattr(u, "quotes", batch)
    return scanner, clock, requests, batch


@pytest.mark.parametrize("market", ["CN", "HK"])
def test_lunch_retains_ranking_and_wakes_for_afternoon(monkeypatch, market):
    scanner, clock, requests, _ = book(monkeypatch, market)
    asyncio.run(scanner.scan(None, market))
    morning = scanner.results[market]
    assert morning["waiting"] == 2
    clock.now = at("12:30:12")
    asyncio.run(scanner.scan(None, market))
    assert len(requests) == 1
    assert scanner.results[market]["at"] == morning["at"]
    assert scanner.results[market]["nextUp"] == morning["nextUp"]
    assert scanner.pace(market) >= 1500
    if market == "CN":
        assert scanner.app.dual.live["at"] == morning["at"]
    clock.now = at("13:00:02")
    asyncio.run(scanner.scan(None, market))
    assert len(requests) == 2
    assert scanner.results[market]["at"] == clock.now.isoformat()
    assert scanner.results[market]["plans"] == morning["plans"]


def test_lunch_cold_start_never_creates_signals_or_fresh_breadth(monkeypatch):
    scanner, clock, requests, _ = book(monkeypatch, "CN")
    clock.now = at("12:59:20")
    asyncio.run(scanner.scan(None, "CN"))
    assert scanner.app.dual.rows and not scanner.app.dual.live
    assert not scanner.results["CN"]["plans"]
    assert scanner.pace("CN") > 90
    clock.now = at("13:00:02")
    asyncio.run(scanner.scan(None, "CN"))
    assert scanner.app.dual.live["at"] == clock.now.isoformat()
    assert len(scanner.results["CN"]["plans"]) == 5


def test_break_keeps_last_ranking_during_inflight_scan_and_restart(monkeypatch):
    scanner, clock, requests, batch = book(monkeypatch, "CN")
    asyncio.run(scanner.scan(None, "CN"))
    morning = scanner.results["CN"]
    clock.now = at("11:29:58")

    async def delayed(*args):
        rows = await batch()
        clock.now = at("11:30:08")
        return rows

    monkeypatch.setattr(u, "quotes", delayed)
    asyncio.run(scanner.scan(None, "CN"))
    assert scanner.results["CN"] == morning
    assert scanner.app.dual.live["at"] == morning["at"]
    clock.now = at("12:48:00")
    scanner.app.dual = dual.Engine(scanner.app)
    scanner = u.Scanner(scanner.app)
    monkeypatch.setattr(u, "quotes", batch)
    asyncio.run(scanner.scan(None, "CN"))
    asyncio.run(scanner.scan(None, "CN"))
    assert len(requests) == 3 and scanner.results["CN"] == morning
    assert scanner.app.dual.rows and not scanner.app.dual.live


def test_discard_break_batch_finishing_after_reopen(monkeypatch):
    scanner, clock, _, batch = book(monkeypatch, "CN")
    clock.now = at("12:59:50")

    async def delayed(*args):
        rows = await batch()
        clock.now = at("13:00:02")
        return rows

    monkeypatch.setattr(u, "quotes", delayed)
    asyncio.run(scanner.scan(None, "CN"))
    assert scanner.wakes["CN"].is_set()
    assert not scanner.results.get("CN") and not scanner.app.dual.live


@pytest.mark.parametrize("market,key", [("CN", "sh600000"), ("HK", "hk00700")])
def test_lunch_skips_stale_feed_repair(monkeypatch, market, key):
    now = at("12:35:00")
    row = dict(
        code=key, market=market, volume=100, amount=1e8,
        stamp=(now - timedelta(minutes=40)).isoformat(),
    )
    monkeypatch.setattr(u.feeds, "quotes", lambda *_: {key: row})
    alt = AsyncMock(return_value={})
    monkeypatch.setattr(u.sources, "pull", alt)

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(200))
        ) as c:
            return await u.quotes(c, [key], {"asOf": now.isoformat()})

    assert asyncio.run(run()) == {key: row}
    alt.assert_not_awaited()
