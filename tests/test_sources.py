import asyncio
import os
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

os.environ["DESK_DB"] = ":memory:"
import app
import sources
from feeds import CN

NOW = datetime(2026, 12, 17, 13, 25, 3, tzinfo=CN)
HK = "hk00700"


def sample(seconds, price=340):
    return {
        "market": "HK",
        "stamp": (NOW - timedelta(seconds=seconds)).isoformat(),
        "px": price,
        "ticker": "00700",
        "name": "腾讯控股",
        "volume": 100,
        "prev": 341,
        "upper": None,
        "lower": None,
        "pe": 12,
        "turn": None,
    }


def test_prefer_but_fail_over():
    data = {"qq": {HK: sample(900)}, "sina": {HK: sample(3)}}
    chosen = sources.select(data, NOW, {"HK": True}, "qq")[HK]
    assert chosen["provider"] == "sina" and app.recent(chosen, NOW)
    assert not app.recent(data["qq"][HK], NOW)
    assert sources.select({"qq": {HK: sample(-90)}}, NOW, {"HK": True}) == {}


@pytest.mark.parametrize(
    "phase,price,expected",
    [
        ("watch", 340.2, "triggered"),
        ("triggered", 339.5, "stop"),
        ("triggered", 340.8, "target"),
    ],
)
def test_refresh_uses_unseen_quote_when_preferred_repeats(
    monkeypatch, phase, price, expected
):
    from universe import Scanner

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz)

    events = []
    plan = dict(
        code=HK,
        name="测试",
        day=str(NOW.date()),
        phase=phase,
        created=sample(6)["stamp"],
        seen=sample(2)["stamp"],
        last=340,
        entry=340.1,
        stop=339.5,
        target=340.8,
    )
    scanner = Scanner(
        SimpleNamespace(get={}.get, commit_scan=lambda _, batch: events.extend(batch))
    )
    scanner.results = {"HK": {"plans": [plan], "ended": []}}

    async def fake(_, source, keys):
        if HK not in keys:
            return {}
        tick = sample(2) if source == "sina" else sample(1, price)
        return {HK: dict(tick, code=HK)}

    monkeypatch.setattr(sources, "pull", fake)
    monkeypatch.setattr(sources, "lb_keys", lambda: (None,))
    monkeypatch.setattr(sources, "datetime", Clock)
    monkeypatch.setattr(app, "providers", sources.Sources())
    monkeypatch.setattr(app, "scanner", scanner)
    monkeypatch.setattr(app, "get", {"preference": "sina"}.get)
    monkeypatch.setattr(app, "now", lambda: NOW)
    monkeypatch.setattr(app, "codes", lambda: [])
    monkeypatch.setattr(app, "status", {})
    monkeypatch.setattr(app, "saved_rows", {})
    monkeypatch.setattr(app, "snapshot", {})
    monkeypatch.setattr(app, "backwards", set())
    monkeypatch.setattr(app.store, "tracks", {})
    monkeypatch.setattr(app.desk, "calculate", lambda _: None)
    asyncio.run(app.refresh(None))
    asyncio.run(app.refresh(None))
    assert [e[1] for e in events] == ["scan82-" + HK + "-" + expected]
    bucket = "plans" if phase == "watch" else "ended"
    assert scanner.results["HK"][bucket][0]["provider"] == "qq"


def test_watermark_fallback_keeps_preferences_and_conflict_checks():
    open_hk = {"HK": True}
    feeds = {"qq": {HK: sample(1)}, "lb": {HK: sample(2)}}
    cutoff = {HK: NOW - timedelta(seconds=2)}
    assert sources.select(feeds, NOW, open_hk)[HK]["provider"] == "lb"
    assert sources.select(feeds, NOW, open_hk, after=cutoff)[HK]["provider"] == "qq"
    earlier = {HK: NOW - timedelta(seconds=3)}
    assert sources.select(feeds, NOW, open_hk, after=earlier)[HK]["provider"] == "lb"
    assert sources.select(feeds, NOW, {"HK": False}, after=cutoff)[HK]["provider"] == "lb"
    feeds["lb"][HK]["px"] = 360
    assert sources.select(feeds, NOW, open_hk, after=cutoff)[HK]["conflict"]


def test_preopen_tick_cannot_mask_first_regular_quote():
    now = NOW.replace(hour=9, minute=30, second=1)
    ticks = {
        name: {HK: dict(sample(0), stamp=(now - timedelta(seconds=age)).isoformat())}
        for name, age in (("qq", 1), ("sina", 2))
    }
    prior = {HK: now - timedelta(days=1)}
    selected = sources.select(ticks, now, {"HK": True}, "sina", prior)
    assert selected[HK]["provider"] == "qq"


def test_conflicting_providers():
    data = {"qq": {HK: sample(2)}, "sina": {HK: sample(3, 362)}}
    chosen = sources.select(data, NOW, {"HK": True})[HK]
    assert chosen["conflict"] and not app.recent(chosen, NOW)


def test_plan_fallback_preserves_conflicts_and_closed_session_preference():
    data = {"qq": {HK: sample(2)}, "sina": {HK: sample(-1, 362)}}
    live = sources.select(data, NOW, {"HK": True}, "sina")[HK]
    assert live["provider"] == "qq" and live["conflict"]
    closed = sources.select(data, NOW, {"HK": False}, "sina")[HK]
    assert closed["provider"] == "sina" and not closed["conflict"]
    marked = {"qq": {HK: dict(sample(1), conflict=True)}}
    assert sources.select(marked, NOW, {"HK": True})[HK]["conflict"]


def test_sina_fields():
    raw = 'var hq_str_rt_hk00700="TENCENT,腾讯控股,340,342.4,342.2,337.6,342,-0.4,-0.117,341.8,342,2337374896,6874084,12.4,0,631,333,2026/12/17,13:25:00,30";'
    row = sources.sina(raw, [HK])[HK]
    assert row["px"] == 342 and row["prev"] == 342.4 and app.recent(row, NOW)
    assert sources.sina(raw, ["hk00001"]) == {}


def test_board_cutoff():
    data = {
        "code": "BK1326",
        "preKPrice": 100,
        "klines": [
            "2026-12-17 09:31,100,100",
            "2026-12-17 13:25,100,102",
            "2026-12-17 13:26,100,90",
        ],
    }
    assert sources.board(data, NOW)[0] == 2
    assert sources.board(data, NOW + timedelta(days=1)) is None


def test_licensed_conversion():
    assert sources.lb_symbol(HK) == "700.HK"
    assert sources.lb_symbol("sz002371") == "002371.SZ"
    row = SimpleNamespace(
        symbol="700.HK",
        timestamp=NOW,
        last_done=300,
        prev_close=310,
        volume=123,
        turnover=37000,
    )
    assert sources.lb_rows([row], {"700.HK": HK})[HK]["stamp"] == NOW.isoformat()


def test_health_and_backoff():
    p = sources.Sources()
    p.log("qq", time.monotonic(), 0)
    assert not p.ready("qq")
    p.log("qq", time.monotonic(), 1)
    assert p.ready("qq")
    assert next(x for x in p.summary({}) if x["id"] == "qq")["rate"] == 50


def test_isolated_failure(monkeypatch):
    async def fake(c, key, keys):
        if key == "qq":
            raise TimeoutError
        return {HK: sample(2)}

    monkeypatch.setattr(sources, "pull", fake)
    monkeypatch.setattr(sources, "lb_keys", lambda: (None,))
    r = asyncio.run(
        sources.Sources().poll(None, [HK], {"HK": True, "US": False}, "auto")
    )
    assert r[HK]["provider"] == "sina"


def test_session_does_not_sit_out_a_double_pause(monkeypatch):
    calls = []

    async def fake(c, key, keys):
        calls.append(key)
        return {HK: sample(2)}

    def paused(seconds):
        p = sources.Sources()
        for k in ("qq", "sina"):
            p.retries[k] = time.monotonic() + seconds
        return p

    monkeypatch.setattr(sources, "pull", fake)
    monkeypatch.setattr(sources, "lb_keys", lambda: (None,))
    opened = {"HK": True, "US": False}
    r = asyncio.run(paused(2).poll(None, [HK], opened, "auto"))
    assert sorted(calls) == ["qq", "sina"] and HK in r
    calls.clear()
    # Outside a session, or once the outage is long, the pause is respected.
    assert not asyncio.run(paused(2).poll(None, [HK], dict(opened, HK=False), "auto"))
    assert not asyncio.run(paused(60).poll(None, [HK], opened, "auto"))
    p = paused(2)
    p.retries.pop("sina")
    asyncio.run(p.poll(None, [HK], opened, "auto"))
    assert calls == ["sina"]


def test_local_boundary():
    async def run():
        transport = httpx.ASGITransport(app=app.app, client=("127.0.0.1", 7080))
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8765"
        ) as c:
            r = await c.get("/api/tick")
            assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
            assert (
                await c.get("/api/state", headers={"Forwarded": "for=remote"})
            ).status_code == 403
            assert (await c.post("/api/sources/auto")).status_code == 403
            assert (
                await c.post(
                    "/api/sources/auto",
                    headers={"X-Desk": "local", "Origin": "https://example.com"},
                )
            ).status_code == 403
            assert (
                await c.post(
                    "/api/sources/auto",
                    headers={"X-Desk": "local", "Origin": "http://127.0.0.1:8765"},
                )
            ).status_code == 200
            assert (await c.get("/chart.js")).status_code == 200

    asyncio.run(run())


def test_double_timeout_gives_slow_feeds_a_bounded_recovery_poll(monkeypatch):
    async def run():
        p = sources.Sources()
        for key in ("qq", "sina"):
            p.log(key, time.monotonic(), 0, 1, "TimeoutError")

        async def get(request):
            await asyncio.sleep(2.35)
            return httpx.Response(200, content=b"ok")

        monkeypatch.setattr(sources, "quotes", lambda *a: {HK: sample(2)})
        monkeypatch.setattr(sources, "sina", lambda *a: {HK: sample(2)})
        monkeypatch.setattr(sources, "lb_keys", lambda: (None,))
        async with httpx.AsyncClient(transport=httpx.MockTransport(get)) as c:
            rows = await p.poll(c, [HK], {"HK": True, "US": False}, "auto")
        assert HK in rows and rows[HK]["stamp"] == sample(2)["stamp"]
        assert not p.retries

    asyncio.run(run())


def test_transport_timeout_does_not_silence_both_feeds_for_two_minutes():
    p = sources.Sources()
    for _ in range(8):
        for key in ("qq", "sina"):
            p.log(key, time.monotonic(), 0, 1, "TimeoutError")
    assert max(p.retries.values()) - time.monotonic() <= 15
    p.log("qq", time.monotonic(), 0, 1, "HTTPStatusError")
    assert p.retries["qq"] - time.monotonic() > 100


def test_joint_timeouts_extend_only_the_recovery_budget(monkeypatch):
    p = sources.Sources()
    for _ in range(2):
        for key in ("qq", "sina"):
            p.log(key, time.monotonic(), 0, 1, "TimeoutError")
    budgets = []

    async def read(client, key, keys, *, budget=1.95):
        budgets.append(budget)
        return {HK: sample(2)}

    monkeypatch.setattr(sources, "pull", read)
    monkeypatch.setattr(sources, "lb_keys", lambda: (None,))
    for _ in range(2):
        asyncio.run(p.poll(None, [HK], {"HK": True, "US": False}, "auto"))
    assert budgets == [10, 10, 1.95, 1.95]
