import asyncio
import sys
import time
from datetime import datetime
from types import SimpleNamespace

import httpx
import pytest

import sources
from android.src.main.python import handset


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(now=0)
    monkeypatch.setattr(
        sources, "time", SimpleNamespace(monotonic=lambda: clock.now, time=time.time)
    )
    monkeypatch.setattr(sources, "lb_keys", lambda: (None,))
    monkeypatch.setattr(sources, "env", lambda: (None,))
    return clock


def test_yahoo_uses_the_current_session_interval_at_open_and_close(clock, monkeypatch):
    calls = []

    async def pull(client, key, codes, **kwargs):
        if key != "yahoo":
            return {}
        calls.append((clock.now, codes[0]))
        return {
            codes[0]: sources.american(codes[0], 100, 99, 1, datetime.now(sources.NY))
        }

    monkeypatch.setattr(sources, "pull", pull)
    feeds = sources.Sources()

    async def run():
        for second, opened in (
            (0, False),
            (2, True),
            (6, True),
            (11, True),
            (12, True),
            (18, False),
            (191, False),
            (192, False),
        ):
            clock.now = second
            await feeds.poll(None, ["usAAPL", "usMSFT"], {"US": opened}, "auto")

    asyncio.run(run())
    assert calls == [(0, "usAAPL"), (6, "usMSFT"), (12, "usAAPL"), (192, "usMSFT")]


def test_yahoo_open_does_not_override_retry_backoff(clock, monkeypatch):
    calls = []

    async def pull(client, key, codes, **kwargs):
        if key == "yahoo":
            calls.append(clock.now)
        return {}

    monkeypatch.setattr(sources, "pull", pull)
    feeds = sources.Sources()
    for _ in range(7):
        feeds.log("yahoo", 0, 0, note="HTTPStatusError")
    for second in (6, 119, 120):
        clock.now = second
        asyncio.run(feeds.poll(None, ["usAAPL"], {"US": True}, "auto"))
    assert calls == [120]


def test_public_connect_errors_keep_fast_timeout_budget(clock, monkeypatch):
    budgets = []

    async def pull(client, key, codes, *, budget=1.95):
        budgets.append(budget)
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(sources, "pull", pull)
    feeds = sources.Sources()
    for attempt in range(8):
        clock.now = 120 * attempt
        asyncio.run(feeds.poll(None, ["hk00700"], {"US": False, "HK": True}, "auto"))
    assert budgets == [1.95] * 16
    assert feeds.retries == {"qq": clock.now + 15, "sina": clock.now + 15}
    for key, note in (
        ("qq", "HTTPStatusError"),
        ("sina", "HTTPStatusError"),
        ("yahoo", "ConnectError"),
    ):
        for _ in range(8):
            feeds.log(key, clock.now, 0, note=note)
        assert feeds.retries[key] - clock.now == 120


def test_failed_batches_preserve_rate_limit_after_connection_error(clock):
    async def handle(request):
        if "hk00000" in str(request.url):
            raise httpx.ConnectError("offline", request=request)
        return httpx.Response(429)

    feeds = sources.Sources()
    codes = [f"hk{i:05d}" for i in range(51)]

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            for attempt in range(8):
                clock.now = 120 * attempt
                await feeds.poll(client, codes, {"US": False, "HK": True}, "auto")

    asyncio.run(run())
    for key in ("qq", "sina"):
        assert feeds.stats[key][-1][-1] == "HTTPStatusError"
        assert feeds.retries[key] - clock.now == 120


@pytest.fixture
def android_feed(monkeypatch):
    feed = SimpleNamespace()

    def jclass(name):
        assert name == "local.guanchao.Feed"
        return feed

    monkeypatch.setitem(sys.modules, "java", SimpleNamespace(jclass=jclass))
    return feed


@pytest.mark.parametrize("status", [200, 302, 429, 503])
def test_android_transport_forwards_http_status(android_feed, status):
    body = b"\x81\x40\x00\xff" if status == 200 else b""

    def read(url, referer, timeout):
        assert url == "https://qt.gtimg.cn/q=hk00700"
        assert referer == "" and timeout == 2000
        return SimpleNamespace(status=status, body=body)

    android_feed.read = read

    async def run():
        async with httpx.AsyncClient(transport=handset.transport()) as client:
            response = await client.get("https://qt.gtimg.cn/q=hk00700", timeout=2)
            assert (response.status_code, response.content) == (status, body)
            if status != 200:
                with pytest.raises(httpx.HTTPStatusError):
                    response.raise_for_status()

    asyncio.run(run())


def test_android_throttling_and_connection_failure_use_distinct_backoff(
    clock, android_feed
):
    def read(url, referer, timeout):
        if url.startswith("https://qt.gtimg.cn/"):
            return SimpleNamespace(status=429, body=b"")
        raise OSError("offline")

    android_feed.read = read
    feeds = sources.Sources()

    async def run():
        async with httpx.AsyncClient(transport=handset.transport()) as client:
            for attempt in range(8):
                clock.now = 120 * attempt
                await feeds.poll(client, ["hk00700"], {"US": False, "HK": True}, "auto")

    asyncio.run(run())
    assert feeds.stats["qq"][-1][-1] == "HTTPStatusError"
    assert feeds.stats["sina"][-1][-1] == "ConnectError"
    assert feeds.retries == {"qq": clock.now + 120, "sina": clock.now + 15}


def test_joint_recovery_cannot_shorten_http_backoff(clock, monkeypatch):
    calls = []

    async def pull(client, key, codes, **kwargs):
        calls.append(key)
        return {}

    monkeypatch.setattr(sources, "pull", pull)
    feeds = sources.Sources()
    for key in ("qq", "sina"):
        feeds.log(key, 0, 0, note="HTTPStatusError")
    clock.now = 1
    asyncio.run(feeds.poll(None, ["hk00700"], {"US": False, "HK": True}, "auto"))
    assert calls == []
