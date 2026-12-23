"""V1 input boundaries, timing and isolated observation lifecycle."""

from datetime import datetime, timedelta

import pytest

import dual
import v1
import v1data
from feeds import CN

DAY = "2026-12-22"
K = "sh600001"
DAYS = ["2026-12-21", "2026-12-18"]
INFO = {"name": "样本", "industry": "电子", "themes": ["智能"]}
METRIC = {
    "ma5": 100,
    "ma10": 99.5,
    "ma20": 98,
    "ma30": 96,
    "first5": True,
    "first10": True,
    "rise5": True,
    "rise10": True,
    "prevLow": 98,
    "cross": False,
    "green": 0,
    "limit": None,
    "bottom": False,
    "rsi": 52,
}
BASE = {"up": 60, "down": 10, "amount": 19000, "sh": 105, "ma": 100}


def at(t):
    return datetime(2026, 12, 22, t // 100, t % 100, tzinfo=CN)


def quote(t=1045, **kw):
    return {
        "code": K,
        "px": 100,
        "lo": 99,
        "hi": 102,
        "prev": 100,
        "open": 100,
        "upper": 110,
        "lower": 90,
        "turn": 5,
        "change": 0,
        "cap": 300,
        "floatCap": 200,
        "name": "样本",
        "stamp": at(t).isoformat(),
    } | kw


def setup_day():
    s = dual.start_day(DAY, {})
    dual.auction(s, at(925), {dual.SH: quote(925), K: quote(925)}, BASE)
    return s


def check(s, t, px=100, **kw):
    f = {DAYS[0]: 1, DAYS[1]: 2, "now": 1, "ts": at(t).isoformat(), "morning": 0.4} | kw
    dual.evaluate(
        s, at(t), {K: quote(t, px=px)}, {K: METRIC}, {K: f}, {K: INFO}, DAYS, BASE
    )


@pytest.mark.parametrize(
    "fields,tier",
    [
        ({}, "A"),
        ({"down": 14}, "B"),
        ({"down": 28}, "D"),
        ({"down": 59}, "E"),
        ({"up": 42}, "C"),
        ({"amount": 14823}, "D"),
        ({"amount": 13999}, "E"),
        ({"sh": 99}, "D"),
        ({"up": 40, "down": 26}, "D"),
    ],
)
def test_tier(fields, tier):
    assert v1.regime(**(BASE | fields))["tier"] == tier


def test_no_hindsight_and_veto():
    s = dual.start_day(DAY, {})
    for t in (915, 920):
        dual.auction(s, at(t), {K: quote(t)}, BASE)
    assert not s["auction"] and not s["alerts"]
    dual.auction(
        s, at(925), {K: quote(925, open=103.01), dual.SH: quote(925, open=100.81)}, BASE
    )
    dual.auction(s, at(926), {K: quote(926)}, BASE)
    check(s, 1045)
    assert (
        not s["orders"] and s["checks"][K] == "竞价高开" and "指数高开" in s["blocks"]
    )
    s = dual.start_day(DAY, {})
    dual.auction(s, at(930), {K: quote(930)}, BASE)
    assert "market" not in s and not s["auction"]


@pytest.mark.parametrize(
    "field,expected",
    [
        ("PARENTNETPROFITTZ", "R13"),
        ("DJD_DPNP_QOQ", "R13"),
        ("KCFJCXSYJLR", "R14"),
        ("KCFJCXSYJLRTZ", "R14"),
        ("TOTALOPERATEREVETZ", "R15"),
        ("DJD_TOI_QOQ", "R15"),
        ("XSMLL", "R16"),
    ],
)
def test_financial_veto(field, expected):
    p = {
        "REPORT_DATE": "2026-09-30",
        "NOTICE_DATE": "2026-10-31",
        "PARENTNETPROFIT": 10,
        "KCFJCXSYJLR": 8,
        "PARENTNETPROFITTZ": 1,
        "DJD_DPNP_QOQ": 1,
        "KCFJCXSYJLRTZ": 1,
        "TOTALOPERATEREVETZ": 1,
        "DJD_TOI_QOQ": 1,
        "XSMLL": 30,
    }
    before = {"REPORT_DATE": "2025-09-30", "NOTICE_DATE": "2025-10-31", "XSMLL": 30}
    assert v1data.finance([p, before], DAY) == "2026-09-30"
    assert v1data.finance([p | {field: 0}, before], DAY) == expected
    assert v1data.finance([p | {field: None}, before], DAY) is None
    assert v1data.finance([p | {"NOTICE_DATE": "2026-12-23"}, before], DAY) is None


def test_top10():
    r = [
        {
            "RANK": i,
            "HOLDER_NAME": str(i),
            "DIRECTION": "不变",
            "HOLD_NUM": 100,
            "HOLD_NUM_CHANGE": 0,
        }
        for i in range(1, 11)
    ]
    assert v1data.top10(r)
    assert v1data.top10(r[:-1]) is None
    r[4]["RANK"] = 4
    assert v1data.top10(r)
    assert v1data.top10(r[:4] + [r[3]] + r[5:]) is None
    r[0].update(DIRECTION="减持", HOLD_NUM_CHANGE=-49)
    assert not v1data.top10(r)
    r[1].update(DIRECTION="新进")
    assert v1data.top10(r)
    r[0].update(HOLD_NUM_CHANGE=-50)
    assert not v1data.top10(r)


@pytest.mark.parametrize(
    "t", [915, 925, 930, 944, 945, 1015, 1044, 1131, 1259, 1430, 1450, 1457, 1500]
)
def test_window(t):
    assert not v1.entry(quote(), METRIC, t)


def test_four_entries():
    q = quote()
    assert v1.entry(q, METRIC, 1045) == "B1"
    assert v1.entry(q, METRIC | {"first5": False}, 1300) == "B2"
    assert v1.entry(q | {"lo": 97}, METRIC | {"first5": False}, 1300) is None
    a = METRIC | {"first5": False, "first10": False, "cross": True}
    assert v1.entry(q, a, 1100) == "B3"
    assert not v1.entry(q, a, 1300) and not v1.entry(q | {"upper": 100}, a, 1100)
    a = a | {"cross": False, "green": 3, "bottom": True, "limit": 93}
    assert v1.entry(quote(px=97, lo=96), a, 1100) == "B4"
    assert not v1.entry(quote(px=97, lo=92), a, 1100)
    assert not v1.entry(quote(px=97, lo=96), a, 1400)


def test_technical_boundaries():
    for q, a in [
        ({"turn": 20}, {}),
        ({}, {"rsi": 70}),
        ({"px": 109}, {}),
        ({}, {"ma20": 90}),
        ({}, {"ma10": 100}),
    ]:
        assert v1.technical(quote(**q), METRIC | a)
    assert not v1.technical(
        quote(px=109), METRIC | {"ma5": 109, "ma10": 107, "ma20": 105}, True
    )


def test_rank_and_refill():
    rows = [{"bp": i, "ma20": 100, "px": 103, "code": str(i)} for i in range(12)]
    assert len(v1.rank(rows)) == 10 and v1.rank(rows)[0]["code"] == "11"
    assert v1.rank(rows[:-1])[0]["code"] == "10"
    assert (
        v1.rank(rows + [rows[-1] | {"code": "closer", "px": 101}])[0]["code"]
        == "closer"
    )


def test_live_gates_and_one_buy():
    s = setup_day()
    check(s, 925)
    check(s, 1000, morning=None)
    assert "缺" in s["checks"][K]
    check(s, 1045, **{DAYS[0]: 0})
    assert not s["ranked"] and not s["orders"]
    check(s, 1045)
    check(s, 1046)
    assert s["ranked"][0]["bp"] == 50
    assert (
        len(s["orders"]) == 1
        and s["book"][K]["weight"] == 4
        and s["book"][K]["stop"] == 99.5
    )
    check(s, 1500, px=92, close=-1)
    assert s["pending"][K]["rule"] == 11 and len(s["orders"]) == 1
    nextday = dual.start_day("2026-12-23", s)
    dual.evaluate(
        nextday, at(930) + timedelta(days=1), {K: quote(930)}, {}, {}, {}, DAYS, BASE
    )
    assert not nextday["book"] and nextday["orders"][0]["side"] == "卖"


def test_risk_caps():
    assert v1.size({}, K, INFO, 4, 100, 50, 50) == (2, "风险超限")
    assert v1.size({}, K, INFO | {"leader": True}, 4, 100, 95, 50)[0] == 3
    p = INFO | {"cost": 100, "stop": 95, "weight": 12}
    book = {"a": p, "b": p}
    assert not v1.size(book, K, INFO, 4, 100, 95, 50)[0]
    assert v1.size(book, K, INFO | {"themes": ["异"]}, 4, 100, 95, 50)[0] == 1
    assert v1.size(book, K, INFO | {"themes": ["异"]}, 4, 100, 95, 24)[0] == 0
    assert not v1.size({"a": p | {"weight": 10, "stop": 80}}, K, INFO, 4, 100, 95, 50)[
        0
    ]


@pytest.mark.parametrize(
    "px,rev,extra,n",
    [
        (93, True, {}, 11),
        (99, True, {}, 12),
        (99, False, {}, 14),
        (99.9, False, {}, 13),
        (101, False, {"weekly": 3}, 15),
        (101, False, {"red60": 7}, 16),
        (101, False, {"div15": True}, 16),
        (101, False, {}, 17),
    ],
)
def test_exit_priority(px, rev, extra, n):
    p = {"cost": 100, "stop": 95, "kind": "B2"}
    assert v1.exit_rule(p, quote(px=px), METRIC | extra, True, rev, True)[0] == n


def test_late_spike_due_only_next_open():
    s = setup_day()
    check(s, 1045)
    dual.sell(s, at(1441), K, quote(), (17, 0.5, "尾盘异动"))
    tomorrow = dual.start_day("2026-12-23", s)
    dual.evaluate(
        tomorrow, at(930) + timedelta(days=1), {K: quote(930)}, {}, {}, {}, DAYS, BASE
    )
    assert tomorrow["book"][K]["weight"] == 2 and not tomorrow["pending"]


def test_notifications():
    s = dual.start_day(DAY, {})
    for i in range(10):
        v1.notify(s, at(1000), 1, str(i), "test")
    assert s["sent"] == 8
    v1.notify(s, at(1000), 5, K, "防守")
    v1.notify(s, at(1001), 5, K, "防守")
    assert len(s["outbox"]) == 9
    v1.remind(s, at(1004))
    assert s["sent"] == 9
    for t in (1005, 1010, 1015):
        v1.remind(s, at(t))
    assert s["sent"] == 10
    v1.notify(s, at(1016), 5, K, "升级", 1)
    assert s["sent"] == 11
    s["alerts"][-1]["ack"] = True
    v1.remind(s, at(1023))
    assert s["sent"] == 11
    v1.notify(s, at(1501), 11, "a", "静默")
    assert s["sent"] == 11
    v1.notify(s, at(1502), 11, "b", "次开", opening=True)
    assert s["sent"] == 12


def test_production_loop_persistence_and_stale_data(monkeypatch):
    import asyncio
    import json
    import sqlite3
    from types import SimpleNamespace

    db = sqlite3.connect(":memory:")
    db.executescript(
        "CREATE TABLE settings(k text primary key,v text);CREATE TABLE alerts(day text,k text,stamp text,msg text,unique(day,k));"
    )
    clock = [at(925)]

    def get(k, default=None):
        r = db.execute("select v from settings where k=?", (k,)).fetchone()
        return json.loads(r[0]) if r else default

    app = SimpleNamespace(
        get=get,
        db=db,
        hhmm=lambda dt: dt.hour * 100 + dt.minute,
        now=lambda: clock[0],
        recent=lambda x, t: x["stamp"] == t.isoformat(),
    )
    e = dual.Engine(app)
    e.save(dual.start_day(DAY, {}))
    e.facts = {"day": DAY, "pool": {K: INFO}, "counts": {"l1": 1, "l2": 1}}
    e.market = {"day": DAY, "inputs": BASE}
    e.bars[K] = []
    fresh = [True]

    async def source(c, n, keys):
        return {k: quote(app.hhmm(clock[0]) if fresh[0] else 930, code=k) for k in keys}

    monkeypatch.setattr(dual.sources, "pull", source)
    monkeypatch.setattr(v1, "indicators", lambda bars, x: dict(METRIC))
    for t in [925, 1000, 1045, 1046]:
        clock[0] = at(t)
        e.live = dict(BASE, day=DAY, at=at(t).isoformat(), valid=100, total=100)
        e.flows[K] = {
            DAYS[0]: 1,
            DAYS[1]: 1,
            "morning": 1,
            "now": 1,
            "ts": at(t).isoformat(),
        }
        fresh[0] = t != 1045
        asyncio.run(e.step(None, DAY, DAYS))
        if t == 1045:
            assert not e.s["book"]
    assert sorted(e.s["rounds"]) == ["09:25", "10:00"]
    restored = dual.Engine(app)
    assert restored.s["book"][K]["weight"] == 4
    assert restored.acknowledge(DAY, 1)
    assert not restored.acknowledge("2026-12-21", 1)
    assert dual.Engine(app).s["alerts"][1]["ack"]
    assert db.execute("select count(*) from alerts").fetchone()[0] == 2
    db.close()


def test_limit_down_and_trade_count():
    s = setup_day()
    check(s, 1045)
    p = s["book"][K]
    p["day"] = DAYS[0]
    dual.sell(s, at(1100), K, quote(px=90), (11, 1, "止损"))
    assert K in s["pending"] and s["book"][K]["weight"] == 4
    for i in range(4):
        k = str(i)
        s["book"][k] = p.copy()
        dual.sell(s, at(1100), k, quote(), (11, 1, "止损"))
    assert len(s["orders"]) == 4 and "3" in s["pending"]


def test_add_once_no_averaging_down():
    s = setup_day()
    check(s, 1045)
    p = s["book"][K]
    p.update(day=DAYS[0], touches=2, touchDay=DAYS[0], lastTouch=DAY)
    s["traded"].clear()
    for px in (99.9, 100, 100.4, 100.5):
        dual.buy(s, at(1100), K, quote(px=px), METRIC, "加仓", INFO)
    assert s["book"][K]["weight"] == 6
    assert s["book"][K]["added"] and s["orders"][-1]["price"] == 100.4


def test_zero_volume_indicative_quote_is_not_a_trade():
    import feeds
    from types import SimpleNamespace

    raw = ["0"] * 51
    for i, value in {
        1: "样本",
        2: "600001",
        3: "100",
        4: "100",
        9: "110",
        10: "320",
        19: "110",
        20: "320",
        30: "20261222092001",
        47: "110",
        48: "90",
    }.items():
        raw[i] = value

    def read():
        return feeds.quotes('v_sh600001="' + "~".join(raw) + '";', {K})[K]

    q = read()
    assert q["px"] == 100 and q["volume"] == 0
    engine = dual.Engine(SimpleNamespace(get={}.get))
    dt = at(920) + timedelta(seconds=30)
    engine.observe({K: q}, DAYS[0], dt, 1)
    assert engine.estimate and engine.estimate["up"] == 1
    assert engine.live["valid"] == 0
    s = dual.start_day(DAY, {})
    dual.auction(s, dt, {K: q}, BASE)
    assert s["samples"]["不可撤"][K][1] == 110 and not s["auction"] and not s["alerts"]
    raw[19] = "109"
    engine.observe({K: read()}, DAYS[0], dt, 1)
    assert engine.estimate is None
    engine.observe({K: q}, DAYS[0], at(924), 1)
    assert engine.estimate is None
    raw[19] = "110"
    raw[30] = "20261222093000"
    assert not read().get("indicative")


def test_auction_scan_keeps_preopen_ranking(monkeypatch):
    import asyncio
    import universe
    from types import SimpleNamespace

    dt = at(920)
    state = {
        "directory82-CN": {"date": DAY, "keys": [K]},
        "market82": {
            "CN": {
                "day": DAY,
                "basis": DAYS[0],
                "plans": [],
                "ended": [],
                "valid": 1,
                "count": 1,
                "at": at(850).isoformat(),
            }
        },
    }
    app = SimpleNamespace(get=state.get, put=state.__setitem__, now=lambda: dt)
    app.dual = dual.Engine(app)
    scanner = universe.Scanner(app)

    async def rows(*args):
        return {K: quote(920, volume=0, market="CN", amount=0, indicative=110)}

    monkeypatch.setattr(universe, "quotes", rows)
    asyncio.run(scanner.scan(None, "CN"))
    assert (
        scanner.results["CN"]["count"] == 1
        and scanner.results["CN"]["at"] == at(850).isoformat()
    )
    assert app.dual.estimate["up"] == 1


def test_timeout_retry_cannot_process_a_previous_day(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    clock = [at(1450)]
    calls = []

    async def source(c, n, keys, **options):
        calls.append(options)
        if not options:
            raise TimeoutError
        clock[0] += timedelta(days=1)
        return {K: quote(1450, code=K)}

    monkeypatch.setattr(dual.sources, "pull", source)
    engine = SimpleNamespace(
        app=SimpleNamespace(now=lambda: clock[0]),
        facts={"day": DAY, "pool": {K: INFO}},
        s={"book": {}},
    )
    asyncio.run(dual.Engine.step(engine, None, DAY, DAYS))
    assert calls == [{}, {"budget": 5}]
    assert engine.s == {"book": {}}


def test_poll_recovery_removes_only_the_resolved_failure(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    app = SimpleNamespace(get={}.get, now=lambda: at(1045), hhmm=lambda _: 1045)
    engine = dual.Engine(app)
    engine.s = dual.start_day(DAY, {})
    engine.facts = {"day": DAY, "pool": {}, "counts": {"l2": None}}
    engine.market = {"day": DAY}
    engine.status("盘前已核验")
    snapshots = []
    sleep = asyncio.sleep

    async def poll(*args):
        if not snapshots:
            raise TimeoutError

    async def flow(*args):
        raise TimeoutError

    async def advance(_):
        await sleep(0)
        snapshots.append(engine.view()["progress"])
        if len(snapshots) >= 3:
            raise asyncio.CancelledError

    monkeypatch.setattr(engine, "step", poll)
    monkeypatch.setattr(engine, "enrich", flow)
    monkeypatch.setattr(asyncio, "sleep", advance)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(engine.loop(None))
    assert "行情待补采" in snapshots[0]
    assert "行情待补采" not in snapshots[-1]
    assert "资金待补采" in snapshots[-1]
    assert "盘前已核验" in snapshots[-1]
