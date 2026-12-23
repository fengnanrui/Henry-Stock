"""Next-session US plans must come from a settled market-wide ranking."""

import asyncio
from datetime import timedelta
from types import SimpleNamespace

import pytest

import feeds
import universe


def market_book(monkeypatch, day):
    close = universe.close_time("US", day).astimezone(feeds.CN)
    state = SimpleNamespace(now=close + timedelta(seconds=28), confirmed=5, rotation=0)
    codes = ["us" + chr(ord("A") + j) for j in range(20)]
    db = {"directory82-US": {"date": day, "keys": codes}}
    app = SimpleNamespace(get=db.get, put=db.__setitem__, now=lambda: state.now)

    def quote(i):
        dt = close if i < state.confirmed else close - timedelta(seconds=20)
        return {
            "code": codes[i],
            "market": "US",
            "stamp": dt.astimezone(feeds.NY).isoformat(),
            "name": codes[i],
            "px": 10,
            "hi": 10.1,
            "lo": 9,
            "change": 6 if 5 + state.rotation <= i < 10 + state.rotation else 2,
            "amount": 100_000_000,
            "volume": 1000,
        }

    async def batch(*args):
        return {k: quote(i) for i, k in enumerate(codes)}

    monkeypatch.setattr(universe, "quotes", batch)
    return close, state, codes, app, quote


@pytest.mark.parametrize(
    "day,target", [("2026-12-23", "2026-12-24"), ("2026-12-24", "2026-12-28")]
)
def test_waits_for_us_closing_publication_then_locks_once(monkeypatch, day, target):
    close, state, codes, app, _ = market_book(monkeypatch, day)
    scanner = universe.Scanner(app)
    asyncio.run(scanner.scan(None, "US"))
    assert not scanner.results.get("US", {}).get("plans")
    assert 0 < scanner.pace("US") <= 15 * 60 - 28
    state.now = close + timedelta(minutes=15)
    asyncio.run(scanner.scan(None, "US"))
    assert not scanner.results["US"]["plans"]
    assert scanner.pace("US") <= 90
    state.confirmed = 19
    state.now += timedelta(seconds=90)
    asyncio.run(scanner.scan(None, "US"))
    record = scanner.results["US"]
    assert (
        record["day"] == target and [p["code"] for p in record["plans"]] == codes[5:10]
    )
    state.rotation = 5
    state.confirmed = 20
    state.now += timedelta(minutes=40)
    scanner = universe.Scanner(app)
    asyncio.run(scanner.scan(None, "US"))
    assert scanner.results["US"]["plans"] == record["plans"]


@pytest.mark.parametrize(
    "mode", ["preopen", "observed", "triggered", "missing", "live"]
)
def test_legacy_preopen_seed_repair_preserves_observed_or_failed_batches(
    monkeypatch, mode
):
    close, state, codes, app, quote = market_book(monkeypatch, "2026-12-23")
    target = "2026-12-24"
    early = [
        universe.make_plan(universe.screen(quote(i)), target, state.now)
        for i in range(5)
    ]
    if mode == "observed":
        early[0]["seen"] = state.now.isoformat()
    if mode == "triggered":
        early[1]["phase"] = "triggered"
    app.put(
        "market82",
        {
            "US": {
                "basis": "2026-12-23",
                "day": target,
                "plans": early,
                "ended": [],
                "valid": 5,
                "total": 20,
                "rejected": {"unclosed": 15},
            }
        },
    )
    state.confirmed = 0 if mode == "missing" else 20
    state.now = close + timedelta(minutes=16)
    if mode == "live":
        state.now = close + timedelta(hours=18)
        app.put("directory82-US", {"date": target, "keys": codes})
    scanner = universe.Scanner(app)
    asyncio.run(scanner.scan(None, "US"))
    after = scanner.results["US"]["plans"]
    if mode == "preopen":
        assert [p["code"] for p in after] == codes[5:10]
    else:
        assert after == early
