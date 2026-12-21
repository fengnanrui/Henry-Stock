import asyncio
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

import daybook
import manual
import models
import pulse
from config import SH, SZ
from feeds import CN

D = datetime(2026, 12, 17, 10, 50, tzinfo=CN)
K = "sh600000"


def test_roll():
    assert pulse.dates(D.replace(hour=14, minute=59))[0] == "2026-12-17"
    assert pulse.dates(D.replace(hour=15, minute=0))[:2] == ("2026-12-18", "2026-12-17")
    assert pulse.dates(D.replace(day=18, hour=16))[0] == "2026-12-21"
    assert pulse.dates(D.replace(day=19, hour=8))[0] == "2026-12-21"


@pytest.mark.parametrize(
    "hour,minute,slot",
    [
        (8, 15, 1),
        (9, 15, 2),
        (9, 25, 3),
        (9, 30, 4),
        (9, 45, 5),
        (10, 15, 6),
        (10, 45, 7),
        (11, 30, 8),
        (13, 0, 9),
        (13, 45, 10),
        (14, 30, 11),
        (14, 50, 12),
        (15, 0, 13),
    ],
)
def test_windows(hour, minute, slot):
    assert manual.when(D.replace(hour=hour, minute=minute)) == manual.STEPS[slot][2]


def test_classes():
    y = [True] * 6
    assert manual.days(y, 1.6, 1.1) == "进攻日"
    assert manual.days(y, -0.1, 2) == "防守日"
    assert manual.days(y, 2, 0.49) == "防守日"
    assert manual.days([True, False, *y[2:]], 0.4, 1) == "换结构日"
    assert manual.days(y[:3] + [None] + y[4:], 2, 2) == "观望日"
    assert manual.days(y[:5] + [False], 2, 2) == "观望日"


def test_fresh_external_and_stale():
    world = {k: dict(stamp="2026-12-17T08:45:00", change=2) for k in pulse.WORLD}
    data = dict(
        world=world, breadth=dict(day="2026-12-16", rise=123, fall=100, up=20, down=10)
    )

    def calc():
        return manual.evaluate(
            data, "2026-12-17", "2026-12-16", 100, 100, [dict(rr=3)] * 2, True, D
        )

    assert calc()["daytype"] == "进攻日"
    world["gb_sox"]["change"] = 3.5
    assert calc()["answers"][0] is False
    world["hf_CHA50CFD"]["stamp"] = "2026-12-16T13:00:00"
    assert calc()["anchor"] is None


def test_limits():
    assert manual.sizing(100, 95, "A", 0, 0, 0, 65) == 4
    assert manual.sizing(100, 95, "S", 0, 0, 0, 65) == 12
    assert manual.sizing(100, 95, "S", 64, 0, 0, 65) == 1
    assert manual.sizing(100, 95, "S", 10, 22, 0, 65) == 3
    assert manual.sizing(100, 95, "S", 0, 0, 2, 65) == 0
    assert manual.sizing(100, 90, "S", 0, 0, 0, 65) == 10
    assert manual.sizing(100, 95, "S", 7, 7, 0.35, 7) == 0
    assert manual.moving(95, 116, 100) == 105
    assert manual.moving(105, 109, 100) == 105


def test_market_tables():
    s = "2026-12-17，市场分布，其中42家涨停，13家跌停，2361家上涨，1892家下跌"
    assert pulse.breadth(s)["down"] == 13
    assert not pulse.breadth("42家涨停")
    both = {
        k: [
            dict(date="20261217", data=["0930 1 1 300000000"]),
            dict(date="20261216", data=["0930 1 1 200000000", "1500 2 4 800000000"]),
        ]
        for k in (SH, SZ)
    }
    res = pulse.volumes(both)
    assert (
        res["estimate"] == 24
        and res["actual"] == 6
        and res["curve"] == [["0930", 50.0]]
    )
    assert pulse.volumes({}) == {}
    assert not pulse.globals_board('var hq_str_hf_NQ="1,2";')


def test_validation():
    assert manual.levels([dict(code=K, stop=9, entry=10, goal=13)])[K]["goal"] == 13
    for val in ["nan", float("inf"), 11, -2]:
        with pytest.raises(ValueError):
            manual.levels([dict(code=K, stop=val, entry=10, goal=13)])
    for k in ("hk00700", "sh000001", "../", "usNVDA"):
        with pytest.raises(ValueError):
            manual.levels([dict(code=k, stop=9, entry=10, goal=13)])
    assert manual.trigger(
        dict(px=12, change=4), dict(imported=False, ma=10), [], 3, 1105
    ).startswith("D")
    assert (
        manual.trigger(dict(px=12, change=4), dict(imported=False, ma=10), [], 3, 1350)
        is None
    )


def setup_board():
    settings = {}
    logs = []
    fake = SimpleNamespace(
        get=settings.get,
        put=lambda k, v: settings.update({k: json.loads(json.dumps(v))}),
        ledger=lambda: dict(cash={"CN": 1000000}, pos={}),
        codes=lambda: [SH, K],
        store=SimpleNamespace(fills=lambda: []),
        log=lambda *x: logs.append(x),
        flows={},
        saved_rows={},
        bars={},
        hhmm=lambda dt: dt.hour * 100 + dt.minute,
    )
    fake.bars[SH] = [
        [str((D - timedelta(days=i)).date()), 100, 100, 102, 99, 1]
        for i in range(45, 0, -1)
    ]
    desk = daybook.Desk(fake)

    def poll(dt, price=102, stock=12, late=0, amount=1):
        stamp = (dt - timedelta(seconds=late)).isoformat()
        fake.snapshot = dict(
            stamp=stamp,
            offline=False,
            history={930 + i: 101 for i in range(16)},
            rows={
                SH: dict(stamp=stamp, px=price, volume=100, change=1, amount=amount),
                K: dict(name="股票", px=stock, change=7, stamp=stamp, volume=10),
            },
        )
        desk.calculate(dt)
        return desk.current

    return desk, poll, logs


def test_lock_restart_and_fuse():
    d, p, _ = setup_board()
    p(D.replace(hour=9, minute=20))
    first = p(D.replace(hour=9, minute=25))
    assert first["locked"] and not first["missed"]
    assert "09:25" in first["auction"]
    with pytest.raises(ValueError):
        d.edit(dict(kind="levels", day=first["day"], stocks=[]), D)
    assert p(D, 99)["daytype"] == "防守日"
    assert p(D + timedelta(minutes=2), 102)["daytype"] == "防守日"
    restart = daybook.Desk(d.a)
    assert restart.lock["broken"]
    assert not restart.view(D)["actions"]
    assert p(D.replace(hour=15))["day"] == "2026-12-18"


def test_notifications():
    d, p, logs = setup_board()
    d.lines = {"day": "2026-12-17", "stocks": {K: dict(entry=10, goal=13, stop=9)}}
    assert not p(D.replace(hour=9, minute=33), stock=8)["actions"]
    assert not p(D, stock=8, late=40)["actions"]
    x = p(D, stock=8)["actions"][0]
    assert x["side"] == "watch" and len(logs) == 1
    p(D + timedelta(minutes=4), stock=8)
    assert len(logs) == 1
    p(D + timedelta(minutes=5), stock=8)
    assert len(logs) == 2
    d.alerts[x["id"]]["ack"] = True
    p(D + timedelta(minutes=12), stock=8)
    assert len(logs) == 2
    p(D + timedelta(minutes=13), stock=11)
    assert not d.alerts


def test_wind_anonymous():
    def check(r):
        assert r.method == "HEAD" and not r.content and "authorization" not in r.headers
        return httpx.Response(401)

    assert asyncio.run(models.connectivity(httpx.MockTransport(check))) == dict(
        status=401, ok=True
    )


@pytest.mark.parametrize(
    "mode,qty",
    [
        ("entry", 200),
        ("late", 0),
        ("break", 0),
        ("proxy", 0),
        ("confirmed", 200),
        ("small", 0),
        ("stale", 0),
        ("conflict", 0),
        ("defense", 0),
    ],
)
def test_entry(mode, qty):
    d, _, _ = setup_board()
    d.a.bars[K] = d.a.bars[SH]
    dt = D.replace(hour=14, minute=31) if mode == "late" else D
    r = dict(
        px=100,
        name="测试",
        stamp=(dt - timedelta(seconds=31 if mode == "stale" else 0)).isoformat(),
        volume=200,
        open=99,
        lo=98,
        change=6,
        turn=3,
        conflict=mode == "conflict",
    )
    x = dict(
        code=K,
        entry=100,
        stop=95,
        goal=103 if mode == "small" else 130,
        grade="A",
        sector="new_sector",
        ma=99,
        rsi=60,
        imported=False,
        flowSource="新浪 R0 备选" if mode in ("proxy", "confirmed") else "东财主力",
    )
    if mode != "proxy":
        d.a.flows[K] = [dt.isoformat(), 0.4]
    actions, _ = d.actions(
        dt,
        {K: r},
        {K: x["sector"]},
        [x],
        {},
        True,
        "破位" if mode == "break" else "守住",
        65,
        "防守日" if mode == "defense" else "进攻日",
    )
    assert sum(s["qty"] for s in actions if s["side"] == "buy") == qty


@pytest.mark.parametrize("today", [0, 100, 500])
def test_exit(today):
    d, _, _ = setup_board()
    d.a.ledger = lambda: dict(
        cash={"CN": 945000}, pos={K: dict(qty=500, today=today, cost=110)}
    )
    r = dict(px=100, name="测试", stamp=D.isoformat(), volume=200)
    actions, risk = d.actions(
        D, {K: r}, {K: "sector"}, [], {}, True, "守住", 65, "进攻日"
    )
    assert actions[0]["qty"] == 500 - today and actions[0]["why"].startswith("止损")
    assert risk["nav"] == 995000 and risk["positions"][0]["stop"] == 104.5


def test_wave_unpriced_session_keeps_fills():
    d, _, _ = setup_board()
    d.a.now = lambda: D.replace(hour=19)

    def fill(i, n, px, rule="manual7-stop"):
        return dict(
            stamp=f"2026-12-{i}T10:21:00", code=K, qty=n, px=px, fee=5, rule=rule
        )

    d.a.store.fills = lambda: [
        fill(11, 200, 30, "override"),
        fill(14, 100, 10),
        fill(16, -100, 11),
    ]
    d.equity = {
        "2026-12-11": {SH: 3600},
        "2026-12-15": {SH: 3620, K: 12},
        "2026-12-16": {SH: 3610},
    }
    w = d.wave()
    assert w["fills"] == 2
    assert [p["nav"] for p in w["points"]] == [1000000, 1000195, 1000090]
    assert w["points"][-1]["draw"] < 0


def test_new_year_android_crosscheck():
    from pathlib import Path

    cn = json.loads(Path("android/src/main/assets/sessions.json").read_text())["CN"]
    for day, after in (
        ("2026-12-31", "2027-01-04"),
        ("2027-02-04", "2027-02-15"),
        ("2027-04-30", "2027-05-06"),
        ("2027-05-07", "2027-05-10"),
        ("2027-09-30", "2027-10-08"),
    ):
        assert pulse.dates(datetime.fromisoformat(day + "T15:01:00+08:00"))[0] == after
        assert list(cn)[list(cn).index(day) + 1] == after


def test_preopen_universe_survives_rank_reset():
    d, _, _ = setup_board()
    day = str(D.date())
    d.current = {"day": day}
    d.data = {"picks": [K]}
    d.update_universe(day, D.replace(hour=8, minute=30))
    assert d.universe == [K]
    d.data["picks"] = []
    d.update_universe(day, D.replace(hour=9, minute=0))
    assert d.universe == [K]
    d.current["universe"] = d.universe
    d.save("day", d.current)
    restart = daybook.Desk(d.a)
    restart.data["picks"] = ["sz300602"]
    restart.update_universe(day, D.replace(hour=9, minute=20))
    assert restart.universe == [K]
    restart.update_universe("2026-12-18", D.replace(hour=15))
    assert restart.universe == ["sz300602"]


def test_lock_awaits_positive_auction_and_preserves_first_trade():
    d, p, _ = setup_board()
    at = D.replace(hour=9, minute=25)
    before = p(at, amount=0)
    assert not before["locked"] and "09:25" not in before["auction"]
    first = p(at + timedelta(seconds=8), amount=593058)
    assert first["locked"] and not first["missed"]
    last = p(at.replace(minute=29), amount=593058.2047)
    assert last["auction"]["09:25"] == first["auction"]["09:25"]
    assert d.auctions[str(at.date())] == first["auction"]["09:25"]


def test_missing_auction_never_backfilled():
    _, p, _ = setup_board()
    at = D.replace(hour=9, minute=29)
    assert not p(at, amount=0)["locked"]
    result = p(at.replace(minute=30))
    assert (
        result["missed"] and not result["chosen"] and "09:25" not in result["auction"]
    )


def test_scan_beyond_three_pages_and_fallback():
    state = {}
    collector = pulse.Collector(state)

    def request(req):
        i = int(req.url.params["page"])
        if i == 4 and req.url.host.startswith("vip."):
            raise httpx.ReadTimeout("slow")
        change = {1: 16, 2: 12, 3: 10, 4: 7, 5: 4}[i]
        row = dict(
            symbol=f"sh60000{i}",
            name="示例",
            trade=8,
            changepercent=change,
            turnoverratio=4,
            mktcap=2500000,
            per=20,
            amount=90000000,
        )
        return httpx.Response(
            200, json=[None, {}, row, dict(row, symbol="sh688001", name="*ST示例")]
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(request)) as c:
            await collector.discover(c, D)

    asyncio.run(run())
    assert state["picks"] == ["sh600004"]
    assert state["discovery"]["pages"] == 5 and state["discovery"]["complete"]
    assert len(state["discovery"]["sources"]) == 2


def test_intraday_rotation_outside_defaults_preserves_lock_and_positions():
    d, p, _ = setup_board()
    p(D.replace(hour=9, minute=25))
    day = str(D.date())
    protected = "sz000123"
    d.a.DEFAULT = [K]
    d.a.put("extra", ["sz300111"])
    d.a.ledger = lambda: dict(pos={protected: dict(qty=10)})
    d.a.put("rules", {"sz300222": {}})
    pool = [f"sh60{i:04d}" for i in range(1, 55)]
    d.data["picks"] = [K, protected, "sz300111", "sz300222"] + pool
    before = json.dumps(d.lock)
    d.update_universe(day, D)
    assert d.intraday == pool[:32] and protected in d.keys() and "sz300222" in d.keys()
    d.update_universe(day, D + timedelta(minutes=3))
    assert set(pool[32:]) <= set(d.intraday)
    assert json.dumps(d.lock) == before
    d.data.update(discovery=dict(at=D.isoformat(), read=0, complete=False), picks=[])
    last = d.intraday[:]
    d.update_universe(day, D)
    assert d.intraday == last


def test_discovery_ranking_filters_proxy_late_or_stale():
    d, p, _ = setup_board()
    p(D)
    fresh = D.isoformat()
    info = dict(at=fresh, read=302, complete=True)
    candidate = dict(
        code=K,
        confirmed=True,
        stamp=fresh,
        passed=True,
        tests=[True] * 7,
        flowSource="腾讯分钟资金",
        flowStamp=fresh,
        grade="A",
        rr=3.5,
        intensity=0.5,
    )
    plan = dict(
        day=str(D.date()),
        prior="2026-12-16",
        stamp=fresh,
        scanInfo=info,
        discovered=[K],
        items=[candidate],
    )
    assert d.discovery(D, plan)["leaders"] == [K]
    assert not d.discovery(D + timedelta(minutes=8), plan)["leaders"]
    for invalid in [
        dict(confirmed=False),
        dict(flowSource=daybook.capital.PROXY),
        dict(flowStamp=(D - timedelta(seconds=100)).isoformat()),
        dict(passed=False),
    ]:
        assert not d.discovery(D, dict(plan, items=[candidate | invalid]))["leaders"]
    d.a.put("extra", [K])
    assert not d.discovery(D, plan)["selected"]


@pytest.mark.parametrize("case", ["missing", "stale", "conflict"])
def test_independent_exit_when_index_unavailable(case):
    d, poll, logs = setup_board()
    d.a.ledger = lambda: dict(
        cash={"CN": 945000}, pos={K: dict(qty=500, today=0, cost=110)}
    )
    poll(D, stock=110)
    t = D + timedelta(seconds=5)
    rows = d.a.snapshot["rows"]
    rows[K].update(px=100, stamp=t.isoformat(), change=-2)
    d.a.snapshot["stamp"] = t.isoformat()
    if case == "missing":
        del rows[SH]
    elif case == "stale":
        rows[SH]["stamp"] = (t - timedelta(seconds=31)).isoformat()
    else:
        rows[SH]["conflict"] = True
    logs.clear()
    d.calculate(t, force=True)
    assert d.current["actions"][0]["why"].startswith("止损")
    assert not d.current["risk"]["indexOK"] and len(logs) == 1
    rows[K]["conflict"] = True
    d.calculate(t, force=True)
    assert not d.current["actions"] and not d.current["risk"]["positions"][0]["fresh"]


def test_sector_cut_is_minimal_and_permutation_invariant():
    from itertools import permutations

    keys = ["sh600000", "sh600001", "sh600002"]
    for order in permutations(keys):
        d, _, _ = setup_board()
        d.a.ledger = lambda order=order: dict(
            cash={"CN": 700000},
            pos={k: dict(qty=1000, today=0, cost=100) for k in order},
        )
        rows = {k: dict(px=100, name=k, stamp=D.isoformat(), volume=200) for k in keys}
        actions, risk = d.actions(
            D, rows, dict.fromkeys(keys, "same"), [], {}, True, "守住", 65, "进攻日"
        )
        assert risk["exposure"] == 30 and [(x["code"], x["qty"]) for x in actions] == [
            (keys[0], 500)
        ]


@pytest.mark.parametrize(
    "px,expected",
    [(109.99, 95), (110, 100), (110.01, 100), (114.99, 100), (115, 105), (115.01, 105)],
)
def test_moving_exact_boundaries(px, expected):
    assert manual.moving(95, px, 100) == expected


def test_partial_exit_new_tick_only():
    import sqlite3
    from operations import Store

    d, _, _ = setup_board()
    db = sqlite3.connect(":memory:")
    db.execute(
        "create table fills(id integer primary key,nonce text unique,stamp text,code text,qty integer,px real,source text)"
    )
    d.a.db = db
    d.a.store = Store(db)
    d.a.ledger = lambda: d.a.store.book(D)

    def row(px, t):
        return dict(name=K, px=px, volume=9999, upper=60, lower=40, stamp=t.isoformat())

    prev = D - timedelta(days=1)
    for i in range(2):
        d.a.store.trade("seed" + str(i), K, 1000, row(50, prev), prev, "test", 0)
    day = str(D.date())
    d.automation = day
    for i, seconds in enumerate([0, 0, 6]):
        t = D + timedelta(seconds=seconds)
        rows = {K: row(46, t)}
        d.a.snapshot = dict(rows=rows)
        actions, _ = d.actions(
            t, rows, {K: "sector"}, [], {}, True, "守住", 65, "进攻日"
        )
        d.notify(dict(day=day, actions=actions), t)
        assert d.a.ledger()["pos"][K]["qty"] == [1000, 1000, 0][i]
        if i == 0:
            assert (
                actions[0]["remaining"] == 1000
                and d.a.store.fills()[-1]["requested"] == -2000
            )
        if i == 1:
            assert "待下一笔" in actions[0]["blocked"]
    db.close()


def test_half_exit_does_not_liquidate_on_repeated_quotes():
    d, _, _ = setup_board()
    d.a.ledger = lambda: dict(
        cash={"CN": 900000}, pos={K: dict(qty=1000, today=0, cost=100)}
    )
    r = dict(px=100, hi=105, open=100, volume=200, name=K, stamp=D.isoformat())

    def exits():
        return d.actions(D, {K: r}, {K: "sector"}, [], {}, True, "守住", 65, "进攻日")[
            0
        ]

    a = exits()[0]
    assert "冲高" in a["why"] and a["qty"] == 500
    d.a.store.fills = lambda: [
        dict(
            code=K,
            rule="manual7-" + a["why"],
            stamp=D.isoformat(),
            qty=-500,
            requested=-500,
        )
    ]
    assert not exits()
    r.update(px=93)
    assert "止损" in exits()[0]["why"]
