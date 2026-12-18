import json
import sqlite3
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import httpx
import pytest

import broker
import strategy
import tickets


def sample(n=210):
    return [
        [
            str(date(2025, 1, 1) + timedelta(days=i)),
            90 + i / 4,
            90 + i / 4 + (i % 6 - 3),
            98 + i / 4,
            82 + i / 4,
            100,
        ]
        for i in range(n)
    ]


def test_no_future():
    s = sample()
    a = strategy.marks(s)
    assert a[:143] == strategy.marks(s[:143])
    before = s[-1][0]
    study = strategy.study(s, before, 10)
    assert study == strategy.study(s[:-1], before, 10)
    assert study["count"] == 209 and study["until"] < before
    s[-2][2] *= 2
    assert [p["early"] for p in study["results"]] == [
        p["early"] for p in strategy.study(s, before, 10)["results"]
    ]


def test_next_open_and_cost():
    x = sample(65)
    x[60][1] = 100
    x[61][1] = 110
    signals = [({}, False)] * 65
    signals[59] = ({"classic": True}, False)
    signals[60] = ({}, True)
    a = strategy.simulate(x, signals, "classic", 60, 65, 0)
    b = strategy.simulate(x, signals, "classic", 60, 65, 0.01)
    assert a["net"] == 10 and b["net"] == round(100 * (1.1 * 0.99 / 1.01 - 1), 2)
    assert a["deals"][0]["buy"] == x[60][0] and a["deals"][0]["sell"] == x[61][0]
    assert strategy.simulate(x, signals, "classic", 61, 65, 0)["net"] == 0


def test_fail_closed_trend():
    r = {"px": 101, "ma": 99, "gap": 2, "ma5": 100, "rsi": 58}

    def match(key):
        return all(x["ok"] for x in strategy.checks(r, key))

    assert match("classic") and not match("confirm")
    r.update(prior20=98, ma60=90, atrPct=4)
    assert match("confirm") and not match("quiet")
    r["atrPct"] = 2
    assert match("quiet")
    assert strategy.study(sample(80), "2030-01-01", 10)["needed"] == 100
    with pytest.raises(ValueError):
        strategy.study(sample()[::-1], "2030-01-01", 10)


@pytest.fixture
def venue():
    db = sqlite3.connect(":memory:")
    tickets.init(db)
    oid = str(uuid4())
    now = datetime.now(UTC)
    responses = {
        "account": {
            "id": str(uuid4()),
            "status": "ACTIVE",
            "cash": "500",
            "buying_power": "500",
            "currency": "USD",
            "trading_blocked": False,
            "account_blocked": False,
            "trade_suspended_by_user": False,
        },
        "assets/AAPL": {
            "symbol": "AAPL",
            "class": "us_equity",
            "tradable": True,
            "status": "active",
            "exchange": "NASDAQ",
        },
        "orders": [],
        "positions": [],
        "stocks/AAPL/trades/latest": {
            "symbol": "AAPL",
            "trade": {"p": 100, "t": now.isoformat()},
        },
        "clock": {
            "is_open": True,
            "timestamp": now.isoformat(),
            "next_close": (now + timedelta(hours=1)).isoformat(),
        },
    }
    sent = []

    def handle(req):
        path = req.url.path.removeprefix("/v2/")
        assert req.url.host == (
            "data.alpaca.markets"
            if path.startswith("stocks")
            else "paper-api.alpaca.markets"
        )
        if req.method == "POST":
            assert path == "orders"
            data = json.loads(req.content)
            sent.append(data)
            responses["orders:by_client_order_id"] = {
                **data,
                "id": oid,
                "status": "new",
                "filled_qty": "0",
            }
            if responses.get("timeout"):
                raise httpx.ReadTimeout("test")
            return httpx.Response(200, json=responses["orders:by_client_order_id"])
        if req.method == "DELETE":
            assert path == "orders/" + oid
            responses["orders:by_client_order_id"]["status"] = "canceled"
            return httpx.Response(204)
        if path == "orders:by_client_order_id":
            assert (
                req.url.params["client_order_id"] == responses[path]["client_order_id"]
            )
        return httpx.Response(200, json=responses[path])

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:

        def draft(side="buy", mode="paper"):
            return tickets.read(db, tickets.create(db, mode, "AAPL", side, 2, "100"))

        yield broker.Broker(db, client, "paper", 500), draft, responses, sent
    db.close()


def approve(prompt):
    return prompt.splitlines()[-2]


def test_no_automatic_submit(venue):
    b, draft, _r, sent = venue
    with pytest.raises(ValueError):
        b.submit(draft(), lambda _: "")
    with pytest.raises(ValueError):
        b.submit(draft(mode="live"), approve)
    with pytest.raises(ValueError):
        b.submit(draft("sell"), approve)
    assert not sent


@pytest.mark.parametrize(
    "case",
    [
        "stale",
        "prices",
        "closed",
        "cash",
        "orders",
        "blocked",
        "limit",
        "expired",
        "changed",
        "discard",
    ],
)
def test_guards(venue, case):
    b, draft, r, sent = venue
    t = draft()
    if case == "stale":
        r["stocks/AAPL/trades/latest"]["trade"]["t"] = "2024-01-01T00:00:00Z"
    if case == "prices":
        r["stocks/AAPL/trades/latest"]["trade"]["p"] = 103
    if case == "closed":
        r["clock"]["is_open"] = False
    if case == "cash":
        r["account"]["cash"] = "50"
    if case == "orders":
        r["orders"] = [{}]
    if case == "blocked":
        r["account"]["trading_blocked"] = True
    if case == "limit":
        b.cap = 199
    if case == "expired":
        t["created"] -= 301
    if case == "changed":
        t["qty"] = 1
    if case == "discard":
        tickets.discard(b.db, t["cid"])
    with pytest.raises(ValueError):
        b.submit(t, approve)
    assert not sent


def test_lost_ack(venue):
    b, draft, r, sent = venue
    t = draft()
    r["timeout"] = True
    with pytest.raises(httpx.ReadTimeout):
        b.submit(t, approve)
    unknown = tickets.read(b.db, t["cid"])
    assert unknown["state"] == "unknown"
    for x in [t, unknown, draft()]:
        with pytest.raises(ValueError):
            b.submit(x, approve)
    assert len(sent) == 1 and sent[0]["position_intent"] == "buy_to_open"
    assert b.lookup(unknown)["state"] == "new"
    r["orders:by_client_order_id"].update(
        status="filled", filled_qty="2", filled_avg_price="99.12"
    )
    assert b.lookup(unknown)["avg"] == "99.12"


def test_sell_and_cancel(venue):
    b, draft, r, sent = venue
    r["positions"] = [
        {
            "side": "long",
            "asset_class": "us_equity",
            "qty": "4",
            "qty_available": "2",
            "symbol": "AAPL",
        }
    ]
    saved = b.submit(draft("sell"), approve)
    assert sent[0]["position_intent"] == "sell_to_close"
    r["orders:by_client_order_id"].update(
        status="partially_filled", filled_qty="1", filled_avg_price="100"
    )
    assert b.lookup(saved)["state"] == "partially_filled"
    final = b.lookup(saved, True, lambda x: "CANCEL PAPER AAPL " + saved["cid"][-8:])
    assert final["state"] == "canceled" and final["filled"] == "1"
    r["orders:by_client_order_id"]["symbol"] = "MSFT"
    with pytest.raises(ValueError):
        b.lookup(saved)


@pytest.mark.parametrize("count", [90, 91])
def test_upgrade_history(count, monkeypatch):
    import os

    os.environ["DESK_DB"] = ":memory:"
    import asyncio

    import app

    old = sample(300)[-count:]
    monkeypatch.setattr(app, "bars", {"hk01810": old})
    monkeypatch.setattr(
        app,
        "snapshot",
        {
            "rows": {
                "hk01810": {"code": "hk01810", "stamp": old[-1][0] + "T16:30:00+08:00"}
            }
        },
    )
    monkeypatch.setattr(
        app, "get", lambda k: old[-1][0] if k.startswith("closed-") else None
    )
    monkeypatch.setattr(app, "put", lambda *a: None)

    async def daily(c, r):
        return sample(300)

    monkeypatch.setattr(app, "daily", daily)
    assert app.needs_history("hk01810")
    asyncio.run(app.enrich(None))
    assert not app.needs_history("hk01810") and len(app.bars["hk01810"]) == 300
