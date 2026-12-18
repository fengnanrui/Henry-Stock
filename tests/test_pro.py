import os

os.environ["DESK_DB"] = ":memory:"
import asyncio
import json
from datetime import datetime, timedelta

import pytest

import app
import offline
from config import BF, BOOK, YK
from execution import jobs, ledger, match, reconcile, stats
from feeds import CN
from operations import rule_hit
from plan import Plan, evaluate
from research import link, positions


def test_demo():
    data = offline.generate()
    assert len(data) == 20
    assert sum(len(d["frames"]) for d in data) == 4840
    assert any(x["review"]["fills"] for x in data)
    for x in data:
        r = x["report"]
        assert r["demo"]
        assert all(b[0] < r["day"] for v in r["series"].values() for b in v)
        assert x["frames"][-1][1]["amount"] > 0
        for item in r["links"]:
            assert all(d < t < r["day"] for d, t, *_ in item["samples"])
        assert x["review"]["ret"] is not None
        assert x["review"]["nav"] > 0
        assert all(
            x["frames"][j][0] < 1131 or x["frames"][j][0] >= 1300 for j in range(242)
        )
        assert sum(p["base"] for p in r["portfolio"]) == 43
        assert sum(p["high"] for p in r["portfolio"]) == 48
        assert sum(p["low"] for p in r["portfolio"]) == 34
    json.dumps(data, allow_nan=False)


def test_no_future():
    source = [["2026-01-" + str(i).zfill(2), i] for i in range(1, 30)]
    a = link(source, source, "2026-01-27", 1)
    b = link(source[:-2] + [["2026-01-28", 1e7]], source, "2026-01-27", 1)
    assert a == b and a["n"] > 20
    assert link([], source, "2026-01-27", 1) == {"n": 0, "samples": []}


def test_schedule():
    assert app.session_day(datetime(2026, 12, 16, 17, tzinfo=CN))[0] == "2026-12-16"
    assert app.session_day(datetime(2026, 12, 16, 18, tzinfo=CN))[0] == "2026-12-17"
    assert app.session_day(datetime(2026, 12, 19, 8, tzinfo=CN))[0] == "2026-12-21"


def test_price_math():
    p = Plan()
    book, sc = positions({k: {"px": v[3], "change": 1} for k, v in BOOK.items()}, p)
    assert book[-2]["rr"] == 3.31 and book[-1]["rr"] == 3.6 and sc[0][2] < 0


def test_hold_clock():
    dt = datetime(2026, 12, 16, 10, tzinfo=CN)
    track = {}
    for i in range(0, 61, 2):
        ts = dt + timedelta(seconds=i)
        assert rule_hit(
            {"kind": "above", "lo": 10, "minutes": 1},
            {"stamp": ts.isoformat(), "px": 10},
            ts,
            track,
        ) == (i == 60)
    ts = dt + timedelta(seconds=90)
    assert not rule_hit(
        {"kind": "above", "lo": 10, "minutes": 1},
        {"stamp": ts.isoformat(), "px": 10},
        ts,
        track,
    )
    assert not rule_hit(
        {"kind": "below", "hi": 8}, {"stamp": ts.isoformat(), "px": 10}, ts, track
    )
    assert rule_hit(
        {"kind": "time", "start": 1000, "end": 1002},
        {"stamp": ts.isoformat(), "px": 10},
        ts,
        track,
    )


def test_alert_cooldown():
    dt = datetime(2026, 12, 17, 10, tzinfo=CN)
    s = evaluate(Plan(), 1000, {}, {})
    for gap, px in [(0, 10), (5, 9), (60, 10), (301, 9), (302, 10)]:
        ts = dt + timedelta(seconds=gap)
        app.store.signals(
            ts,
            s,
            {},
            {},
            {BF: {"px": px, "volume": 10, "stamp": ts.isoformat(), "name": "测试"}},
            {BF: {"lo": 10, "hi": 11}},
            {"CN": True},
            None,
        )
    assert len(app.logrows()) == 2
    x = asyncio.run(app.evidence(app.logrows()[0][-1]))
    assert x["custom"]["quote"]["px"] == 10


def test_match():
    dt = datetime(2026, 12, 16, 10, tzinfo=CN)
    quote = {
        "stamp": dt.isoformat(),
        "px": 10,
        "upper": 11,
        "lower": 9,
        "volume": 10000,
    }
    a = ledger([], "2026-12-16")
    for hour, minute in [
        (9, 20),
        (9, 31),
        (9, 44),
        (11, 31),
        (12, 0),
        (14, 30),
        (14, 57),
    ]:
        with pytest.raises(ValueError):
            match(BF, 100, quote, dt.replace(hour=hour, minute=minute), a)
    with pytest.raises(ValueError):
        match(BF, 100, {**quote, "px": 11}, dt, a)
    f = match(BF, 1800, quote, dt, a)
    assert f["qty"] == 1000 and f["fee"] > 0
    with pytest.raises(ValueError):
        match(BF, -100, quote, dt, ledger([f], "2026-12-16"))
    b = ledger([f], "2026-12-17")
    with pytest.raises(ValueError):
        match(BF, -100, {**quote, "px": 9}, dt + timedelta(days=1), b)
    sale = match(BF, -1000, {**quote, "px": 10.8}, dt + timedelta(days=1), b)
    assert sale["fee"] > f["fee"] and sale["pnl"] > 0
    rev = reconcile(
        "2026-12-17",
        [f, sale],
        {BF: {"stamp": "2026-12-17T15:00:00+08:00", "px": 10.5, "prev": 10}},
        [],
        None,
        None,
    )
    assert rev["nav"] == ledger([f, sale], "2026-12-17")["cash"]["CN"]
    assert stats([rev], [f, sale])["win"] == 100


def test_stage_lock(monkeypatch):
    monkeypatch.setattr(app, "now", lambda: datetime(2026, 12, 17, 10, tzinfo=CN))
    with pytest.raises(app.HTTPException):
        asyncio.run(app.save(Plan(day="2026-12-17")))
    assert asyncio.run(app.generate(None)) is None


def test_no_lot():
    work = jobs(
        {"events": {"first": "entry"}},
        {BF: {"px": 550}},
        ledger([], "2026-12-16"),
        datetime.now(CN),
        set(),
    )
    assert work[0][2] == 0


def test_missing_close():
    f = {
        "code": YK,
        "stamp": "2026-12-17T14:15:00+08:00",
        "qty": 100,
        "fee": 5,
        "px": 87,
        "rule": "override",
    }
    rev = reconcile("2026-12-17", [f], {}, [], None, None)
    assert rev["nav"] is None and rev["missing"] == [YK] and rev["violations"] == 1


def test_frequency_with_insufficient_history():
    from research import branch_frequency

    assert branch_frequency([100] * 20) == (None, 0)
    assert branch_frequency([100] * 20 + [101, 99]) == (50.0, 2)
    assert branch_frequency(list(range(100))) == (100.0, 60)
