import asyncio
import json
import os
from datetime import datetime, timedelta

import httpx
import pytest

os.environ["DESK_DB"] = ":memory:"
import app
import feeds
import inspection
import sources

dt = datetime(2026, 12, 17, 10, 20, tzinfo=feeds.CN)
key = "hk00700"
row = {
    "name": "测试股票",
    "code": key,
    "ticker": "00700",
    "px": 100,
    "prev": 99,
    "stamp": dt.isoformat(),
    "volume": 5,
    "market": "HK",
}
opened = {"HK": True, "US": False, "CN": True}
bar = ["2026-12-16", 100, 100, 102, 98, 40]


def test_cache_only(monkeypatch):
    async def empty(*args):
        return {}

    monkeypatch.setattr(app, "now", lambda: dt)
    monkeypatch.setattr(app, "saved_rows", {key: row})
    monkeypatch.setattr(
        app,
        "snapshot",
        {"rows": {key: row}, "q": {key: 100}, "history": {}, "stamp": dt.isoformat()},
    )
    monkeypatch.setattr(app.providers, "poll", empty)
    asyncio.run(app.refresh(None))
    s = asyncio.run(app.state())
    assert not s["rows"] and not s["radar"] and s["old"] and not s["q"]
    item = next(x for x in s["coverage"] if x["code"] == key)
    assert item["cache"] and item["px"] == 100 and not item["received"]
    assert len(s["coverage"]) == len(app.codes())


def test_no_clock_regression(monkeypatch):
    async def delayed(*args):
        return {key: dict(row, stamp=(dt - timedelta(seconds=5)).isoformat(), px=99)}

    monkeypatch.setattr(app, "now", lambda: dt)
    monkeypatch.setattr(app, "saved_rows", {key: row})
    monkeypatch.setattr(app, "backwards", set())
    monkeypatch.setattr(app, "snapshot", {})
    monkeypatch.setattr(app.providers, "poll", delayed)
    asyncio.run(app.refresh(None))
    item = next(x for x in app.coverage(dt, True, opened) if x["code"] == key)
    assert "报价时间倒退" in item["issues"] and item["px"] == 100
    assert not app.snapshot["rows"]


def test_replica_jitter_keeps_the_newest_quote(monkeypatch):
    # One provider's replicas answer a second or two apart. Nothing newer has
    # arrived, so the accepted quote stays instead of blanking the symbol.
    async def replica(*args):
        return {key: dict(row, stamp=(dt - timedelta(seconds=2)).isoformat(), px=99)}

    monkeypatch.setattr(app, "now", lambda: dt)
    monkeypatch.setattr(app, "saved_rows", {key: row})
    monkeypatch.setattr(app, "backwards", set())
    monkeypatch.setattr(app, "snapshot", {})
    monkeypatch.setattr(app.providers, "poll", replica)
    asyncio.run(app.refresh(None))
    assert app.snapshot["rows"][key] is row and app.saved_rows[key] is row
    item = next(x for x in app.coverage(dt, False, opened) if x["code"] == key)
    assert not app.backwards and "报价时间倒退" not in item["issues"]

    async def disputed(*args):
        late = (dt - timedelta(seconds=2)).isoformat()
        return {key: dict(row, stamp=late, px=99, conflict=True)}

    monkeypatch.setattr(app.providers, "poll", disputed)
    asyncio.run(app.refresh(None))
    assert app.backwards == {key} and app.saved_rows[key] is row


def test_incomplete_pool():
    other = "usAAPL"
    results = inspection.coverage(
        [key, other], {key: row}, {}, {key: [bar]}, opened, dt, 30
    )
    assert results[0]["issues"] == ["样本 1/100"]
    assert results[1]["issues"] == ["未收到报价", "缺少日线"]
    assert not inspection.stale_bars([bar], "2026-12-17", "HK")
    assert inspection.stale_bars([bar], "2026-12-18", "HK")
    assert (
        inspection.coverage(
            [key], {key: row}, {}, {}, opened, dt + timedelta(minutes=1), 30
        )[0]["issues"][0]
        == "报价超时"
    )


def test_reject_bad_series():
    for b in [
        [bar, bar],
        [["2026-12-18", 1, 1, 2, 1, 1]],
        [[*bar[:3], 90, 89, 5]],
        [[*bar[:5], float("nan")]],
    ]:
        assert not feeds.valid_series(b, "2026-12-17")
    assert inspection.clean({key: [bar], "bad": [bar, bar]}, dt) == {key: [bar]}


def test_isolated_quotes():
    group = {
        key: row,
        "usMSFT": {"stamp": None},
        "usAAPL": dict(row, market="US", prev=0),
    }
    assert list(sources.select({"qq": group}, dt, opened)) == [key]


def test_split_timeout(monkeypatch):
    async def get(r):
        if "rt_hk00700" in str(r.url):
            raise httpx.ReadTimeout("timeout")
        return httpx.Response(200, content=b"ok")

    monkeypatch.setattr(sources, "sina", lambda *a: {"usAAPL": 1})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(get)) as c:
            return await sources.pull(c, "sina", [key] * 50 + ["usAAPL"])

    assert asyncio.run(run()) == {"usAAPL": 1}


@pytest.mark.parametrize("sym", ["0700.HK", "0001.HK"])
def test_fallback_daily(sym):
    def get(r):
        if "ifzq" in r.url.host:
            return httpx.Response(503)
        assert r.url.path.endswith("0700.HK")
        data = {
            "meta": {"symbol": sym, "currency": "HKD"},
            "timestamp": [dt.timestamp()],
            "indicators": {
                "quote": [
                    {
                        k: [x]
                        for k, x in zip(
                            ("open", "close", "high", "low", "volume"), bar[1:]
                        )
                    }
                ]
            },
        }
        return httpx.Response(200, json={"chart": {"result": [data]}})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(get)) as c:
            return await feeds.daily(c, row)

    result = asyncio.run(run())
    if sym == "0700.HK":
        assert feeds.bar_source(result) == "Yahoo 收盘价"
    else:
        assert result == []


@pytest.mark.parametrize("unsafe", [True, False])
def test_model_is_read_only(unsafe):
    labels = ["日线不足", "行情质量"]
    study = {"skipped": ["usMSFT"], "profiles": [], "total": 52}

    def respond(req):
        assert (
            req.url.host == "127.0.0.1"
            and req.url.port == 11434
            and b"usMSFT" not in req.content
        )
        content = json.dumps({"order": ["SEND_ORDER"] if unsafe else labels[::-1]})
        return httpx.Response(
            200, json={"choices": [{"message": {"content": content}}]}
        )

    def run():
        return asyncio.run(
            inspection.prioritize("test", labels, study, httpx.MockTransport(respond))
        )

    if unsafe:
        with pytest.raises(ValueError):
            run()
    else:
        assert run() == labels[::-1]


def test_model_outage(monkeypatch):
    monkeypatch.setenv("GUANCHAO_MODEL", "local")
    monkeypatch.setattr(app, "codes", list)
    monkeypatch.setattr(app, "request_history", lambda *a: [])
    monkeypatch.setattr(app, "put", lambda *a: None)
    monkeypatch.setattr(app, "scan", {"revision": 0})

    async def fail(*args):
        raise httpx.ReadTimeout("test")

    monkeypatch.setattr(inspection, "prioritize", fail)
    asyncio.run(app.scan_once(None))
    assert "回退" in app.scan["model"] and app.scan["flags"] == ["历史局限"]


@pytest.mark.parametrize(
    "lag,age,keep", [(3, 0, True), (3.01, 0, False), (1, 31, False)]
)
def test_jitter_never_replays_quotes_as_plan_events(monkeypatch, lag, age, keep):
    accepted = dt - timedelta(seconds=age)
    prior = dict(row, stamp=accepted.isoformat())
    observed = []

    async def replica(*args):
        stamp = (accepted - timedelta(seconds=lag)).isoformat()
        return {key: dict(row, stamp=stamp, px=120)}

    monkeypatch.setattr(app, "now", lambda: dt)
    monkeypatch.setattr(app, "saved_rows", {key: prior})
    monkeypatch.setattr(app, "backwards", set())
    monkeypatch.setattr(app, "snapshot", {})
    monkeypatch.setattr(app.providers, "poll", replica)
    monkeypatch.setattr(app.scanner, "observe", lambda rows, now: observed.extend(rows))
    asyncio.run(app.refresh(None))
    assert key not in observed
    assert (key in app.snapshot["rows"]) == keep
    assert app.saved_rows[key] == dict(row, stamp=accepted.isoformat())


@pytest.mark.parametrize(
    "symbol,venue,clock,checked,due",
    [
        ("hk00700", "HK", "12:09", "12:11", True),
        ("hk00700", "HK", "12:00", "12:05", False),
        ("hk00700", "HK", "12:04", "12:11", False),
        ("usAAPL", "US", "13:00", "13:01", True),
        ("usAAPL", "US", "12:59", "13:01", False),
        ("usAAPL", "US", "15:30", "15:31", False),
        ("sh600000", "CN", "15:00", "15:01", True),
    ],
)
def test_half_day_bar_refresh(monkeypatch, symbol, venue, clock, checked, due):
    def local(t):
        return datetime.fromisoformat("2026-12-24T" + t).replace(tzinfo=feeds.tz(venue))

    now = local(checked)
    quote = dict(row, code=symbol, market=venue, stamp=local(clock).isoformat())
    history = [["2026-12-23", 1, 1, 1, 1, 1]] * 100
    monkeypatch.setattr(app, "now", lambda: now)
    monkeypatch.setattr(app, "snapshot", {"rows": {symbol: quote}})
    monkeypatch.setattr(app, "bars", {symbol: history})
    monkeypatch.setattr(app, "history_due", {})
    metadata = {}
    monkeypatch.setattr(app, "put", metadata.__setitem__)
    monkeypatch.setattr(app, "get", metadata.get)
    assert bool(app.request_history([symbol], now, False)) is due

    async def daily(client, item):
        return history + [["2026-12-24", 1, 1, 1, 1, 1]]

    monkeypatch.setattr(app, "daily", daily)
    asyncio.run(app.enrich(None))
    assert ("closed-" + symbol in metadata) is due
    assert not app.request_history([symbol], now, False)
