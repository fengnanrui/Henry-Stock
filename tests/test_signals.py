import os

os.environ["DESK_DB"] = ":memory:"
import asyncio
from datetime import datetime, timedelta

import pytest

import app
import signals
from execution import ledger
from feeds import CN
from plan import BF, SH, Plan, evaluate

now = datetime(2026, 12, 16, 10, 50, tzinfo=CN)
p = Plan()


def row(dt=now):
    return {
        "px": 101,
        "volume": 300,
        "ma": 98,
        "ma5": 100,
        "rsi": 60,
        "gap": 3,
        "upper": 110,
        "stamp": dt.isoformat(),
        "name": "测试",
    }


def classify(k, r, dt=now, qty=0, enabled=True, opened=True, state=None):
    a = ledger([], dt.date().isoformat())
    if qty:
        a["pos"][k] = {"cost": 100, "qty": qty, "today": 0}
    return signals.build(
        {k: r},
        a,
        {"CN": opened, "HK": opened, "US": opened},
        dt,
        p,
        state or evaluate(p, 1050, {}, {}),
        enabled,
        enabled,
    )[0]


@pytest.mark.parametrize(
    "seconds,conflict,opened,active",
    [
        (0, False, True, True),
        (31, False, True, False),
        (0, True, True, False),
        (1, False, False, False),
    ],
)
def test_live_market_guard(seconds, conflict, opened, active):
    r = {**row(now - timedelta(seconds=seconds)), "conflict": conflict}
    card = classify("hk00700", r, opened=opened)
    assert card["active"] is active
    assert len(list(signals.notices([card], {"hk00700": r}))) == int(active)


def test_simulated_positions():
    key = "hk00700"
    card = classify(key, {**row(), "px": 93}, qty=10)
    assert card["active"] and card["side"] == "sell" and card["available"] == 10
    assert classify(key, row(), qty=0)["side"] == "buy"
    assert not classify("sh600036", row())["active"]
    assert classify("sh600030", {**row(), "px": 20})["qty"] == 0


def test_plan_fail_closed():
    r = {**row(), "px": 550, "upper": 610}
    assert not classify(BF, r)["active"]
    assert not classify(BF, r, enabled=False)["active"]
    q = {
        SH: 3620,
        BF: 550,
        "sz399006": 2400,
        "sh000688": 1350,
        "sector": 0.3,
        "amount": 13000,
        "down": 20,
    }
    s = evaluate(p, 1050, q, {}, locked=("守住", 945))
    assert classify(BF, r, state=s)["active"]
    q.pop("sector")
    assert not classify(BF, r, state=evaluate(p, 1050, q, {}, locked=("守住", 945)))[
        "active"
    ]


def test_replay_timing():
    d = p.day.isoformat()
    try:
        for t, px in [(945, 3605), (948, 3600)]:
            q = {SH: px}
            app.remember_minute(p, t, q, evaluate(p, t, q, {}))
        a = asyncio.run(app.playback(0, d))
        assert a["history"] == {945: 3605} and a["times"] == [945, 948]
        assert 948 not in a["history"]
    finally:
        app.db.execute("delete from minutes where day=?", (d,))
        app.db.commit()


def test_preview_after_close():
    assert app.report_session(now.replace(hour=15, minute=10))[0] == "2026-12-17"
    assert app.report_session(now.replace(hour=14, minute=50))[0] == "2026-12-16"
