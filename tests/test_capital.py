from datetime import datetime, timedelta
from types import SimpleNamespace
import asyncio

import httpx
import pytest

import capital as c
from feeds import CN
from pulse import code

DAY = "2026-12-17"
DT = datetime(2026, 12, 17, 10, 45, 25, tzinfo=CN)
K = "sh600519"


def router():
    a = SimpleNamespace(
        now=lambda: DT,
        flows={},
        saved_rows={},
        put=lambda *args: None,
        get=lambda k, d: d,
    )
    d = SimpleNamespace(
        a=a,
        collector=SimpleNamespace(health={}),
        basis={},
        cashflows={},
        save=lambda *args: None,
    )
    return c.Router(d)


def qq(k=K, stamp="202612171045", net="-3456743"):
    return {
        "code": 0,
        "data": {
            "todayFundFlow": {"stockCode": k},
            "historyFundFlow": {
                "oneDayKlineList": [dict(date=DAY, price="28.21", mainNetIn=net)]
            },
            "todayFundTrend": {
                "stockCode": k,
                "minList": [dict(time=stamp, MainNetInflow=net, Price="28.21")],
            },
        },
    }


def star(k=K, headline=True):
    return (
        f"<title>股票({k[2:]})_资金流向</title>最新交易日：{DAY if headline else '2026-12-18'}<span>主力净流入</span><strong>-4938.17万</strong><td>超大单净流入</td><td>大单净流入</td><tr>"
        + "".join(
            "<td>" + x + "</td>"
            for x in [DAY, "1.2亿", "1%", "-4,375万", "2%", "3", "4", "5", "6"]
        )
        + "</tr>"
    )


def test_numbers():
    assert c.qq_day(qq(), K, DAY, 28.21) == -0.034567
    assert c.qq_day(qq(), K, DAY, 27) is None
    assert c.qq_day(qq(), K, "2026-12-16", 28.21) is None
    assert c.qq_day(qq("sz000001"), K, DAY, None) is None
    assert c.star_day(star(), K, DAY) == -0.493817
    assert c.star_day(star(headline=False), K, DAY) == 0.7625
    assert c.star_day(star(), K, "2026-12-16") is None
    assert c.star_day(star(), "sh600520", DAY) is None
    assert c.sina_day([dict(opendate=DAY, trade=10, r0_net=150000000)], DAY, 10) == 1.5
    assert (
        c.sina_day([dict(opendate=DAY, trade=10, r0_net=150000000)], DAY, 10.04) is None
    )
    for v in ("nan", "inf", False, "-"):
        with pytest.raises(ValueError):
            c.amount(v)


@pytest.mark.parametrize(
    "stamp", ["202612171046", "202612171043", "202612161045", "202612170925"]
)
def test_not_live(stamp):
    assert c.qq_min(qq(stamp=stamp), K, DT) is None


def test_valid_minute():
    assert c.qq_min(qq(net="0"), K, DT) == (DT.replace(second=0), 0)
    assert (
        c.east_min(dict(code=K[2:], klines=["2026-12-17 10:45,40000000"]), K, DT)[1]
        == 0.4
    )
    assert c.qq_min(qq("sz000001"), K, DT) is None
    r = router()
    assert r.ingest(K, DT, 1, c.BULK, DT)
    assert not r.ingest(K, DT - timedelta(seconds=5), -1, c.MINUTE, DT)
    assert r.app.flows[K][1] == 1


def test_scope():
    assert all(
        code(k)
        for k in [
            K,
            "sz000001",
            "sz001111",
            "sz002222",
            "sz300602",
            "sz301999",
            "sh688999",
        ]
    )
    assert not any(
        code(k) for k in ["sh000001", "sz399001", "sz399006", "hk00001", "../600519"]
    )


def test_holes_only_and_failover():
    r = router()
    k2 = "sz000001"
    hit = []

    def run(req):
        hit.append(req.url.host)
        if req.url.host == "proxy.finance.qq.com":
            k = req.url.params["code"]
            if k == k2:
                return httpx.Response(200, json={"code": 0, "data": {}})
            return httpx.Response(200, json=qq(k))
        return httpx.Response(200, text=star(k2))

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(run)) as client:
            for _ in range(2):
                await r.fill(client, [K, k2, k2, "sz399001"], DAY, DT)

    asyncio.run(scenario())
    assert (
        len(hit) == 3
        and r.desk.cashflows[K]["source"] == c.DAILY
        and r.desk.cashflows[k2]["source"] == c.DETAIL
    )


def test_live_missing_and_recovery():
    r = router()

    def run(req):
        if req.url.host == "proxy.finance.qq.com":
            raise httpx.ReadTimeout("timeout")
        return httpx.Response(
            200,
            json={"data": {"code": K[2:], "klines": ["2026-12-17 10:45,-99000000"]}},
        )

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(run)) as client:
            await r.fill(client, [K], DAY, DT, True)
            assert r.app.flows[K][1] == -0.99 and r.labels[K][1] == c.EM_MIN
            for _ in range(4):
                await r.attempt(client, c.MINUTE, K, DAY, None, DT)
            assert r.health[c.MINUTE]["n"] == 3 and r.backoff[c.MINUTE] > 0
        r.backoff[c.MINUTE] = 0
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json=qq()))
        ) as client:
            assert await r.attempt(client, c.MINUTE, K, DAY, None, DT)
            assert r.health[c.MINUTE]["failures"] == 0

    asyncio.run(scenario())


def test_audit():
    import session_audit

    b = dict(
        stamp=DT.isoformat(),
        day=DAY,
        prior="2026-12-16",
        phase="首笔买入",
        issue="",
        daytype="进攻日",
        locked=True,
        missed=False,
        answers=[True] * 6,
        branch="守住",
        line=3160,
        passed=1,
        chosen=[dict(code=K)],
        auction={"09:25": {}},
        items=[
            dict(
                code=K,
                confirmed=True,
                flowStamp=DT.isoformat(),
                flow=1,
                flowSource=c.MINUTE,
                passed=True,
            )
        ],
        actions=[
            dict(
                code=K,
                side="buy",
                why="回踩",
                name="测试",
                qty=200,
                ack=False,
                id="test",
            )
        ],
        feeds={},
    )
    state = dict(
        handbook=b,
        rows={K: dict(stamp=DT.isoformat(), volume=2)},
        log=[[1, "12-17 10:45:00", "测试 · 回踩"]],
        old=False,
    )
    a = session_audit.observe(state, DT)
    assert (
        a["sources"] == {K: c.MINUTE} and not a["issues"] and a["actions"][0]["logged"]
    )
    b["items"][0]["flowStamp"] = "2026-12-16"
    stale = session_audit.observe(state, DT)
    assert stale["missing"] == [K] and "买入条件需复核" in stale["issues"]
    summary = session_audit.summarize([stale, a], DAY)
    assert (
        "50.00%" in summary and "有对应日志" in summary and "缺项恢复 1 次" in summary
    )


def test_daily_does_not_replace_live_entry():
    r = router()
    r.desk.cashflows[K] = dict(day="2026-12-16", source=c.DAILY, amount=1)
    assert not r.ingest(K, DT - timedelta(days=1), 1, c.DAILY, DT)
    assert not r.app.flows


def test_minute_duplicate_retry_before_expiry(monkeypatch):
    r = router()
    clock = [1000]
    monkeypatch.setattr(c.time, "monotonic", lambda: clock[0])
    r.app.now = lambda: DT + timedelta(seconds=clock[0] - 1000)
    prev = DT.replace(second=0) - timedelta(minutes=1)
    assert r.ingest(K, prev, 1, c.MINUTE, DT)
    calls = []

    async def read(client, src, key, day, price, dt):
        calls.append(src)
        return (prev, 1) if len(calls) == 1 else (DT.replace(second=0), 2)

    r.read = read

    async def scenario():
        await r.fill(None, [K], DAY, DT, True)
        await r.fill(None, [K], DAY, DT, True)
        assert calls == [c.MINUTE]
        clock[0] += 5
        await r.fill(None, [K], DAY, r.app.now(), True)
        assert r.app.flows[K][0] == DT.replace(second=0).isoformat()
        assert len(calls) == 2

    asyncio.run(scenario())


def test_midday_backfill_is_not_a_live_trade():
    r = router()
    noon = DT.replace(hour=12)
    for minute in (29, 30):
        stamp = DT.replace(hour=11, minute=minute, second=0)
        point = c.qq_min(qq(stamp=stamp.strftime("%Y%m%d%H%M")), K, noon)
        assert point and r.ingest(K, *point, c.MINUTE, noon)
        assert not c.fresh(stamp, noon)
        assert not c.morning_snapshot(stamp, noon.replace(hour=13))
        assert not c.morning_snapshot(stamp, noon + timedelta(days=1))
    assert not c.qq_min(qq(stamp="202612171128"), K, noon)
    assert not c.qq_min(qq(stamp="202612171131"), K, noon)
    assert not c.qq_min(qq(stamp="202612171130"), K, noon.replace(hour=13))
