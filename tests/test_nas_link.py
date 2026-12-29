"""In-process primary + client. No listeners, live data, real credentials or disk DB."""

import asyncio
import hashlib
import json
import sqlite3
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

import nas_link as link
import nas_server as server
from android.src.main.python import handset

NOW = datetime.fromisoformat("2027-01-01T00:00:02+08:00")
DAY = "2026-12-31"


class Engine:
    def __init__(self):
        self.CONFIG = {"version": "9.0.0"}
        self.db = sqlite3.connect(":memory:")
        self.db.executescript(
            "create table alerts(id integer primary key,day,k,stamp,msg,unique(day,k));"
            "create table settings(k text primary key,v text);"
        )
        self.now = lambda: NOW

    async def state(self):
        return {
            "universe": {"markets": {"US": {"plans": [{"code": "usABC"}]}}},
            "v1": {"book": {}},
            "handbook": {
                "active": True,
                "actions": ["watch"],
                "journal": {"note": "private"},
            },
            "opened": {"US": True},
            "planRev": 4,
            "rows": {"usABC": {}},
            "old": False,
            "stamp": NOW.isoformat(),
            "sources": [],
            "coverage": [],
            "account": "private",
            "rules": "private",
        }

    def get(self, key, default):
        row = self.db.execute("select v from settings where k=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def add(self, key, text="buy", stamp="12-31 23:59:58"):
        self.db.execute(
            "insert into alerts(day,k,stamp,msg) values(?,?,?,?)",
            (DAY, key, stamp, text),
        )
        self.db.commit()

    async def alert_page(self, after, through):
        return self.db.execute(
            "select id,stamp,msg,k,day from alerts where id>? and id<=? order by id",
            (after, through),
        ).fetchall()

    async def run_local(self):
        await asyncio.Event().wait()


@pytest.fixture()
def pair(tmp_path, monkeypatch):
    primary, device = Engine(), Engine()
    mirror = device.mirror = link.Mirror(device, tmp_path / "client")
    key = "a" * 64
    link.atomic(tmp_path / "devices" / "demo", hashlib.sha256(key.encode()).hexdigest())
    api = server.endpoint(primary, tmp_path)

    def connect(code):
        headers = {} if code == "unauthorized" else {"Authorization": "Bearer " + key}
        return code, httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api),
            base_url="https://test",
            headers=headers,
        )

    monkeypatch.setattr(link, "connection", connect)
    yield primary, mirror
    primary.db.close()
    device.db.close()


@pytest.mark.parametrize(
    "address", ["127.0.0.1", "192.168.1.1", "100.63.255.255", "100.128.0.0", "8.8.8.8"]
)
def test_reject_non_tailnet_addresses(address):
    with pytest.raises(ValueError, match="invalid host"):
        link.connection("GC9:" + address + ":" + "a" * 64 + ":AA==")


def test_read_only_authorized_projection(pair):
    primary, _ = pair
    primary.add("v2-private", "private")
    primary.add("scan82-usABC-triggered")
    primary.add("v1-1-0", "sell")
    primary.add("monitor-gap-123", "gap")

    async def run():
        async with link.connection("unauthorized")[1] as client:
            assert (await client.get("/v1/snapshot")).status_code == 401
        async with link.connection("demo")[1] as client:
            assert (await client.post("/v1/snapshot")).status_code == 405
            assert (await client.post("/api/paper")).status_code == 404
            assert (await client.get("/api/state")).status_code == 404
            assert (
                await client.get("/v1/snapshot", headers={"Origin": "https://test"})
            ).status_code == 403
            p = await link.receive(client, 0, "")
            assert [row[0] for row in p["events"]] == [2, 3, 4]
            assert "private" not in json.dumps(p)
            assert "account" not in p["view"] and "rules" not in p["view"]
            assert p["view"]["universe"]["markets"]["US"]["plans"][0]["code"] == "usABC"
            delta = await server.snapshot(primary, 4, p["rev"])
            assert "view" not in delta and delta["events"] == []

    asyncio.run(run())


def test_pair_reject_replacement_and_drop_stale_actions(pair, monkeypatch):
    primary, mirror = pair
    primary.add("scan82-usABC-triggered")
    now = 500
    monkeypatch.setattr(link, "time", SimpleNamespace(time=lambda: now))

    async def run():
        nonlocal now
        await mirror.switch("main")
        assert mirror.info()["connected"]
        with pytest.raises(httpx.HTTPStatusError):
            await mirror.switch("unauthorized")
        assert mirror.file.read_text() == "main"
        now += 16
        offline = mirror.overlay({"account": "own"})
        assert offline["old"] and not offline["nas"]["connected"]
        assert offline["nas"]["last"] == NOW.isoformat()
        assert not offline["rows"] and not offline["handbook"]["actions"]
        assert mirror.view["handbook"]["actions"] and offline["account"] == "own"
        await mirror.switch(None)
        assert not mirror.file.exists() and mirror.info()["mode"] == "local"
        assert not mirror.view and mirror.client_task is None

    asyncio.run(run())


@pytest.mark.parametrize("skew", [-12, 12])
def test_device_clock_neither_hides_live_stop_nor_revives_old_notice(pair, skew):
    primary, mirror = pair
    primary.add("scan82-usB-triggered", "expired", "12-31 23:59:23")
    primary.add("scan82-usABC-stop", "stop", "01-01 00:00:01")
    mirror.a.now = lambda: NOW + timedelta(seconds=skew)
    asyncio.run(mirror.switch("main"))
    assert (
        abs(
            (
                datetime.fromisoformat(mirror.overlay({})["alertNow"]) - NOW
            ).total_seconds()
        )
        < 1
    )
    posts = asyncio.run(handset.notification_batch(mirror.a, 0, 2))
    assert len(posts) == 2 and "expired" not in posts[0][1] and "stop" in posts[1][1]
    asyncio.run(mirror.switch(None))
    assert mirror.alert_now() == mirror.a.now()


def test_partial_wrong_or_stale_payload_cannot_advance_cursor(pair):
    primary, mirror = pair
    primary.add("scan82-usABC-triggered")
    p = asyncio.run(server.snapshot(primary, 0, ""))
    for bad in (
        dict(p, events=[]),
        dict(p, events=p["events"] * 2),
        dict(p, latest=0),
        dict(p, at=(NOW - timedelta(seconds=31)).isoformat()),
        dict(p, view={}),
    ):
        with pytest.raises((ValueError, KeyError)):
            link.validate(bad, 0, "", NOW)

    async def run():
        for raw in (b'{"schema":1,', b"x" * (link.MAX_BODY + 1)):
            async with httpx.AsyncClient(
                base_url="https://test",
                transport=httpx.MockTransport(
                    lambda req, content=raw: httpx.Response(200, content=content)
                ),
            ) as c:
                with pytest.raises(ValueError):
                    await mirror.pull("main", c)
        assert mirror.a.get("nas.cursor.main", 0) == 0 and not mirror.view

    asyncio.run(run())


def test_replay_is_idempotent_and_each_primary_has_its_own_watermark(pair):
    primary, mirror = pair
    for db in (primary, mirror.a):
        db.add("scan82-usABC-triggered")
    packet = asyncio.run(server.snapshot(primary, 0, ""))
    events = link.validate(packet, 0, "", NOW)
    for source in ("main", "main", "other"):
        mirror.ingest(source, packet, 0, events)
    rows = asyncio.run(mirror.a.alert_page(0, 20))
    assert [r[3] for r in rows] == [
        "scan82-usABC-triggered",
        "scan82-nas.main.usABC-triggered",
        "scan82-nas.other.usABC-triggered",
    ]
    assert (
        mirror.a.get("nas.cursor.main", 0) == mirror.a.get("nas.cursor.other", 0) == 1
    )


def test_recovery_pages_without_rate_limit_or_old_event_duplicates(pair, monkeypatch):
    primary, mirror = pair
    for i in range(201):
        primary.add(f"v1-{i}-0")

    async def run():
        caught_up = asyncio.Event()

        async def pause(delay):
            caught_up.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(mirror, "pause", pause)
        mirror.start()
        try:
            await mirror.switch("main")
            assert mirror.a.get("nas.cursor.main", 0) == 100
            await asyncio.wait_for(caught_up.wait(), 3)
            assert not mirror.error and mirror.a.get("nas.cursor.main", 0) == 201
            assert len(await mirror.a.alert_page(0, 500)) == 201
        finally:
            await mirror.stop()

    asyncio.run(run())


def test_network_loss_then_unchanged_plan_catches_up_on_new_alerts(pair, monkeypatch):
    primary, mirror = pair
    primary.add("scan82-usABC-triggered")
    receive = link.receive

    async def run():
        resumed = asyncio.Event()
        attempts = []

        async def intermittent(client, after, rev):
            attempts.append(after)
            if len(attempts) == 2:
                primary.add("scan82-usABC-stop", "sell")
                raise httpx.ConnectError("offline")
            return await receive(client, after, rev)

        async def pause(delay):
            if len(attempts) == 2:
                assert not mirror.info()["connected"]
                assert not mirror.overlay({})["handbook"]["actions"]
                assert mirror.a.get("nas.cursor.main", 0) == 1
            else:
                resumed.set()
                await asyncio.Event().wait()

        monkeypatch.setattr(link, "receive", intermittent)
        monkeypatch.setattr(mirror, "pause", pause)
        mirror.start()
        try:
            await mirror.switch("main")
            await asyncio.wait_for(resumed.wait(), 3)
            assert attempts == [0, 1, 1] and mirror.info()["connected"]
            assert mirror.a.get("nas.cursor.main", 0) == 2
            assert [r[2] for r in await mirror.a.alert_page(0, 20)] == [
                "buy · NAS",
                "sell · NAS",
            ]
        finally:
            await mirror.stop()

    asyncio.run(run())


def test_failed_write_retries_without_consuming_signal(pair, monkeypatch):
    primary, mirror = pair
    primary.add("scan82-usABC-stop", "sell")
    mirror.a.db.execute("""create trigger fail_cursor before insert on settings
                    begin select raise(abort,'simulate write error'); end""")
    mirror.file.parent.mkdir()
    mirror.file.write_text("main")
    mirror.reset(True)

    async def run():
        done = asyncio.Event()

        async def pause(delay):
            if mirror.error:
                assert "账本" in mirror.error
                assert not await mirror.a.alert_page(0, 10)
                assert mirror.a.get("nas.cursor.main", 0) == 0
                mirror.a.db.execute("drop trigger fail_cursor")
                await asyncio.sleep(0.2)
            else:
                done.set()
                await asyncio.Event().wait()

        monkeypatch.setattr(mirror, "pause", pause)
        mirror.start()
        try:
            await asyncio.wait_for(done.wait(), 3)
            assert mirror.a.get("nas.cursor.main", 0) == 1
            assert len(await mirror.a.alert_page(0, 10)) == 1
        finally:
            await mirror.stop()

    asyncio.run(run())


def test_end_lifespan_during_pair_does_not_leave_a_second_poller(
    pair, monkeypatch, tmp_path
):
    monkeypatch.setenv("GUANCHAO_HOME", str(tmp_path))
    monkeypatch.setenv("DESK_DB", ":memory:")
    import app

    _, mirror = pair
    monkeypatch.setattr(app, "mirror", mirror)
    monkeypatch.setattr(app, "is_primary", True)
    monkeypatch.setattr(app.app.state, "client", None, raising=False)
    receive = link.receive

    async def run():
        started = asyncio.Event()
        finish = asyncio.Event()

        async def delayed(*args):
            started.set()
            await finish.wait()
            return await receive(*args)

        monkeypatch.setattr(link, "receive", delayed)
        lifecycle = app.lifespan(app.app)
        await lifecycle.__aenter__()
        first = mirror.client_task
        mirror.start()
        assert mirror.client_task is first
        pair_task = asyncio.create_task(mirror.switch("main"))
        await asyncio.wait_for(started.wait(), 3)
        stop = asyncio.create_task(lifecycle.__aexit__(None, None, None))
        await asyncio.sleep(0)
        finish.set()
        await asyncio.gather(pair_task, stop)
        assert first.done() and mirror.client_task is None
        assert not mirror.info()["connected"]

        # Paired devices must not silently enter a paper trade at a stale
        # local quote, mutate an inactive engine or enable its own rules.
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app.app),
            base_url="http://localhost",
            headers={"X-Desk": "local"},
        ) as web:
            for path in (
                "paper",
                "add/usABC",
                "rule/usABC",
                "auto/true",
                "v1/ack/2026-12-31/0",
            ):
                method = "PUT" if path.startswith("rule/") else "POST"
                response = await web.request(method, "/api/" + path, json={})
                assert response.status_code == 409
            assert (await web.post("/api/nas/local")).is_success
            assert not mirror.paired and mirror.client_task is None

    asyncio.run(run())


def test_screen_off_sends_events_but_no_quote_book_and_resumes(pair):
    primary, mirror = pair
    primary.active = lambda m, _: m == "US"
    primary.snapshot = {"stamp": NOW.isoformat(), "offline": False}
    mirror.paired = True

    async def run():
        source, client = link.connection("demo")
        async with client:
            await mirror.pull(source, client)
            mirror.set_background(True)
            primary.add("scan82-usABC-stop", "sell")
            await asyncio.sleep(0.2)
            await mirror.pull(source, client)
            assert mirror.brief["opened"]["US"] and not mirror.info()["stale"]
            assert mirror.a.get("nas.cursor." + source, 0) == 1
            mirror.set_background(False)
            assert mirror.kick.is_set() and mirror.overlay({})["nas"]["stale"]
            await asyncio.sleep(0.2)
            await mirror.pull(source, client)
            assert not mirror.brief and not mirror.overlay({})["nas"]["stale"]

    asyncio.run(run())
