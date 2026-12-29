"""A new scan may still contain market snapshots preceding the actual vacancy."""

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

import feeds
import universe as u

DAY = "2026-12-23"


def setup_book(market):
    tick = datetime.fromisoformat(DAY + "T09:31:33").replace(tzinfo=feeds.tz(market))
    prefix = {"CN": "sh60000", "HK": "hk0000", "US": "usFIX"}[market]
    codes = [prefix + (chr(65 + i) if market == "US" else str(i)) for i in range(5)]
    key = {"CN": "sh600099", "HK": "hk00999", "US": "usANT"}[market]
    clock = SimpleNamespace(now=tick.astimezone(feeds.CN) + timedelta(seconds=8))

    def sample(offset, **changes):
        return {
            "code": key,
            "name": "candidate",
            "market": market,
            "volume": 100000,
            "amount": 1_278_000_000,
            "change": 3.39,
            "px": 142.53,
            "hi": 143.0,
            "lo": 140.45,
            "stamp": (tick + timedelta(seconds=offset)).isoformat(),
        } | changes

    previous = [
        u.make_plan(u.screen(sample(-60, code=k)), DAY, tick - timedelta(seconds=55))
        for k in codes
    ]
    store = {
        "directory82-" + market: {"date": DAY, "keys": codes + [key]},
        "market82": {market: {"day": DAY, "plans": previous, "ended": []}},
    }
    app = SimpleNamespace(
        now=lambda: clock.now,
        get=store.get,
        put=store.__setitem__,
        commit_scan=lambda result, _: store.update(market82=result),
    )
    scanner = u.Scanner(app)
    scanner.observe({codes[0]: sample(0, code=codes[0], px=140)}, tick)
    assert len(scanner.results[market]["ended"]) == 1
    return scanner, clock, sample, codes, key


@pytest.mark.parametrize("market", ["CN", "HK", "US"])
def test_refill_refreshes_pre_exit_quote_and_uses_new_high(monkeypatch, market):
    scanner, clock, sample, _codes, key = setup_book(market)
    calls = []
    original = scanner.results[market]["plans"].copy()

    async def fetch(client, keys, status):
        calls.append(keys)
        if len(calls) == 1:
            return {k: sample(-13, code=k) for k in keys}
        assert keys == [key]
        return {key: sample(8, hi=143.93, px=143.17, change=3.86)}

    monkeypatch.setattr(u, "quotes", fetch)
    asyncio.run(scanner.scan(None, market))
    result = scanner.results[market]
    assert result["plans"][:4] == original
    replacement = result["plans"][4]
    assert replacement["entry"] == 144.074
    assert replacement["stop"] == 141.913
    assert replacement["target"] == 148.396
    assert result["refillChecked"] == 1 and result["refillPending"] == 0
    assert len(calls) == 2 and result["read"] == 6
    for offset, price in [(28, 143.33), (47, 141.91)]:
        clock.now += timedelta(seconds=20)
        assert u.advance(replacement, sample(offset, px=price), clock.now) is None
    assert replacement["phase"] == "invalid"


@pytest.mark.parametrize("market", ["CN", "HK", "US"])
@pytest.mark.parametrize("fallback", ["fresh", "before_exit", "conflict", "close_only"])
def test_cached_primary_repairs_only_the_vacancy(monkeypatch, market, fallback):
    scanner, _, sample, _, key = setup_book(market)
    calls = []

    # At observation time the primary print is 21 seconds old, yet it is
    # 13 seconds earlier than the vacancy. It is only suitable for ranking.
    def primary(raw, keys):
        return {k: sample(-13, code=k) for k in keys}

    async def secondary(client, provider, keys):
        calls.append((provider, keys))
        return {
            key: sample(
                -1 if fallback == "before_exit" else 7,
                hi=143.93,
                px=143.17,
                conflict=fallback == "conflict",
                closeOnly=fallback == "close_only",
            )
        }

    async def run():
        transport = httpx.MockTransport(lambda req: httpx.Response(200, text="cached"))
        async with httpx.AsyncClient(transport=transport) as client:
            await scanner.scan(client, market)

    async def no_wait(_):
        pass

    monkeypatch.setattr(u.feeds, "quotes", primary)
    monkeypatch.setattr(u.sources, "pull", secondary)
    monkeypatch.setattr(asyncio, "sleep", no_wait)
    asyncio.run(run())
    result = scanner.results[market]
    assert calls == [("sina", [key])]
    assert result["refillChecked"] == 1
    if fallback == "fresh":
        assert len(result["plans"]) == 5 and result["refillPending"] == 0
        assert result["plans"][-1]["code"] == key
        assert result["plans"][-1]["entry"] == 144.074
    else:
        assert len(result["plans"]) == 4 and result["refillPending"] == 1


@pytest.mark.parametrize(
    "failure", ["unchanged", "missing", "conflict", "timeout", "future", "idle", "drop"]
)
def test_bad_refresh_never_locks_old_threshold_and_recovers(monkeypatch, failure):
    scanner, clock, sample, _codes, key = setup_book("US")
    refreshed = False

    async def fetch(client, keys, status):
        if refreshed:
            return {key: sample(27)}
        if len(keys) > 1:
            return {key: sample(-13)}
        if failure == "timeout":
            raise TimeoutError
        if failure == "missing":
            return {}
        if failure == "future":
            return {key: sample(13)}
        if failure == "idle":
            return {key: sample(6, volume=0)}
        if failure == "drop":
            return {key: sample(4, change=-1)}
        if failure == "conflict":
            return {key: sample(4, conflict=True)}
        return {key: sample(-13)}

    monkeypatch.setattr(u, "quotes", fetch)
    asyncio.run(scanner.scan(None, "US"))
    assert len(scanner.results["US"]["plans"]) == 4
    if failure != "drop":
        assert scanner.results["US"]["refillPending"] == 1
        assert 0 < scanner.pace("US") <= 30
    refreshed = True
    clock.now += timedelta(seconds=20)
    asyncio.run(scanner.scan(None, "US"))
    assert scanner.results["US"]["plans"][-1]["code"] == key


def test_another_exit_during_targeted_refresh_still_waits(monkeypatch):
    scanner, clock, sample, codes, key = setup_book("US")
    scanner.wakes["US"].clear()

    async def fetch(client, keys, status):
        if len(keys) > 1:
            return {key: sample(-13), "usSECOND": sample(7, code="usSECOND", change=2)}
        clock.now += timedelta(seconds=2)
        scanner.observe({codes[1]: sample(9, code=codes[1], px=140)}, clock.now)
        return {key: sample(8)}

    monkeypatch.setattr(u, "quotes", fetch)
    asyncio.run(scanner.scan(None, "US"))
    result = scanner.results["US"]
    assert result["deferredSlots"] == 1 and len(result["plans"]) == 4
    assert result["plans"][-1]["code"] == key and scanner.wakes["US"].is_set()


def test_delayed_market_does_not_force_continuous_full_scans(monkeypatch):
    scanner, clock, sample, codes, _key = setup_book("US")

    async def delayed(client, keys, status):
        return {k: sample(-13, code=k) for k in keys}

    monkeypatch.setattr(u, "quotes", delayed)
    for seconds in (30, 30, 90, 300):
        asyncio.run(scanner.scan(None, "US"))
        assert len(scanner.results["US"]["plans"]) == 4
        assert scanner.pace("US") == seconds
        clock.now += timedelta(seconds=seconds)
    another = sample(450, code=codes[1], px=140)
    scanner.observe({codes[1]: another}, clock.now)
    asyncio.run(scanner.scan(None, "US"))
    assert scanner.pace("US") == 30


@pytest.mark.parametrize("market", ["CN", "HK"])
def test_lunch_does_not_relax_intraday_refill_freshness(monkeypatch, market):
    scanner, clock, sample, _codes, key = setup_book(market)
    hour, minute = (11, 31) if market == "CN" else (12, 1)
    clock.now = clock.now.replace(hour=hour, minute=minute)
    old = clock.now - timedelta(minutes=10)

    async def cached(client, keys, status):
        return {key: sample(0, stamp=old.isoformat())}

    monkeypatch.setattr(u, "quotes", cached)
    asyncio.run(scanner.scan(None, market))
    assert len(scanner.results[market]["plans"]) == 4
    assert scanner.results[market]["refillPending"] == 1
