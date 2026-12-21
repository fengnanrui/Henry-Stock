import asyncio
import os
from datetime import datetime, timedelta

import pytest

os.environ["DESK_DB"] = ":memory:"
from fastapi import HTTPException

import app
from feeds import CN, NY, active, factors, replay
from plan import BF, CY, KC, SH, YK, Plan, decision, evaluate

p = Plan()
h = {t: 3605 for t in range(930, 946)}
q = {
    SH: 3636,
    CY: 2340,
    KC: 1330,
    BF: 545,
    YK: 89,
    "sector": 0.02,
    "amount": 12500,
    "down": 40,
    "noon": 6000,
}


def test_branch():
    assert decision(h, p.line, 944)[1] is None
    assert decision(h, p.line, 945) == ("守住", 945)
    assert decision({**h, 937: 3602.09}, p.line, 1015) == ("未确认", None)
    assert decision({t: v for t, v in h.items() if t != 940}, p.line, 1015)[1] is None
    under = {t: 3599 for t in h}
    assert "reduce" in evaluate(p, 1015, q, under)["events"]
    assert "reduce" not in evaluate(p, 1045, q, under)["events"]
    assert "first" not in evaluate(p, 1045, q, under)["events"]
    assert app.live_plan(p, 945, q, h, False, record=True)["branch"] == "守住"
    assert app.live_plan(p, 1015, q, under, False, record=True)["branch"] == "守住"


def test_windows():
    for t, keys in [
        (944, []),
        (1044, []),
        (1045, ["first"]),
        (1129, ["first"]),
        (1130, []),
        (1300, ["second"]),
        (1345, ["yak"]),
        (1430, []),
        (1450, []),
    ]:
        assert [
            w["key"]
            for w in evaluate(p, t, q, h, True)["windows"]
            if w["status"] == "已触发"
        ] == keys
    assert "second" not in evaluate(p, 1300, q, h)["events"]
    assert "second" not in evaluate(p, 1300, {**q, SH: 3634}, h, True)["events"]
    assert "yak" not in evaluate(p, 1400, {**q, "noon": 5999}, h)["events"]


@pytest.mark.parametrize(
    "k,v",
    [
        (SH, 3602),
        (CY, 2322),
        (KC, 1317),
        ("sector", 0),
        ("amount", 12499),
        ("down", 41),
        (BF, 566.01),
    ],
)
def test_block(k, v):
    for d in [{**q, k: v}, {a: b for a, b in q.items() if a != k}]:
        assert "first" not in evaluate(p, 1045, d, h)["events"]


@pytest.mark.skipif(not app.ARCHIVE.exists(), reason="个人回放文件不随源码分发")
def test_replay():
    r = replay()
    assert len(r["frames"]) == 242
    assert all("down" not in x["q"] for x in r["frames"][:-1])
    s = asyncio.run(app.playback(75))
    assert s["at"] == 945 and s["q"][BF] == 566.55
    assert max(s["history"]) == 1045
    assert not any("江丰" in e["msg"] for e in s["log"])
    assert any("江丰" in e["msg"] and e["t"] == 1449 for e in r["log"])


def test_calendars():
    t = datetime(2026, 12, 16, 11, 45, tzinfo=CN)
    assert not active("CN", t) and active("HK", t) and not active("US", t)
    assert active("US", t.replace(hour=23))
    assert not active("US", datetime(2026, 12, 25, 10, 0, tzinfo=NY))
    assert not active("CN", t.replace(day=19))


def test_idle_loop_wakes_for_the_open():
    late = datetime(2026, 12, 21, 22, 29, 59, 950000, tzinfo=CN)
    assert not app.rushing(late) and app.rushing(late + timedelta(seconds=1))
    # Ten second idle ticks straddled the US open by 9.9 s on 2026-12-21.
    assert app.idle(False, 0.1, late) == pytest.approx(0.07)
    assert app.idle(False, 0.1, late.replace(second=30)) == pytest.approx(9.9)
    assert app.idle(True, 0.3, late) == pytest.approx(2.1)
    assert app.idle(True, 5, late) == 0.15


def test_factors():
    x = factors([[f"2026-11-{i:02}", "0", i] for i in range(1, 26)], "2026-11-25", 25)
    assert x["ma"] == 15.5 and x["ma5"] == 23 and x["rsi"] == 100


def test_ledger(monkeypatch):
    dt = datetime(2026, 12, 16, 10, 45, tzinfo=CN)
    monkeypatch.setattr(app, "now", lambda: dt)
    data = {
        k: {"px": 50, "volume": 20, "upper": 55, "lower": 45, "stamp": dt.isoformat()}
        for k in [BF, "hk00700", "usAMD"]
    }
    monkeypatch.setattr(app, "snapshot", {"rows": data, "stamp": dt.isoformat()})

    def trade(k, n, nonce, price=50):
        return asyncio.run(
            app.paper(
                app.Order(
                    qty=abs(n),
                    side="buy" if n > 0 else "sell",
                    nonce="testing-" + nonce,
                    code=k,
                    price=price,
                    confirm=True,
                    reason="测试偏离",
                )
            )
        )

    assert trade(BF, 100, "cn") and trade(BF, 100, "cn")
    assert app.ledger()["cash"]["CN"] == 994993.95
    for n in [-100, 3, 100000]:
        with pytest.raises(HTTPException):
            trade(BF, n, str(n))
    with pytest.raises(HTTPException):
        trade(BF, 100, "bad", 51)
    data[BF]["stamp"] = (dt - timedelta(minutes=5)).isoformat()
    with pytest.raises(HTTPException):
        trade(BF, 100, "lag")
    assert trade("hk00700", 1, "hk")
    with pytest.raises(HTTPException):
        trade("usAMD", 1, "us_closed")
    dt = dt.replace(hour=23)
    data["usAMD"]["stamp"] = dt.isoformat()
    assert trade("usAMD", 1, "us") and trade("usAMD", -1, "us2")
    assert app.ledger()["cash"] == {"CN": 994993.95, "US": 100000, "HK": 999950}


def test_refresh_crossing_open_repolls_without_idle_delay(monkeypatch):
    clock = datetime(2026, 12, 21, 22, 29, 59, 950000, tzinfo=CN)
    polls = []
    delays = []

    async def refresh(client):
        nonlocal clock
        polls.append(clock)
        clock += timedelta(milliseconds=100)

    async def pause(task, seconds):
        nonlocal clock
        task.close()
        delays.append(seconds)
        if len(delays) == 2:
            raise asyncio.CancelledError
        clock += timedelta(seconds=seconds)
        raise TimeoutError

    monkeypatch.setattr(app, "first_poll", asyncio.Event())
    monkeypatch.setattr(app, "now", lambda: clock)
    monkeypatch.setattr(app, "refresh", refresh)
    monkeypatch.setattr(app.desk, "current", {})
    monkeypatch.setattr(asyncio, "wait_for", pause)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(app.watch(None))
    assert len(polls) == 2 and not app.rushing(polls[0]) and app.rushing(polls[1])
    assert delays[0] == pytest.approx(0.02)
    assert 0.15 <= delays[1] <= 2.4
