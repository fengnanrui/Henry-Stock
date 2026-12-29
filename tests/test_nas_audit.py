"""No providers, credentials, production ledgers or live services are involved."""

import asyncio
import json
import sqlite3
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import dual
import nas_audit as n
import universe


def engine(day, market="CN"):
    w = n.session(market, day)
    db = sqlite3.connect(":memory:")
    db.execute("create table alerts(id integer primary key, day, k, stamp, msg)")
    db.execute("pragma query_only=on")
    app = SimpleNamespace(
        scanner=SimpleNamespace(results={}, errors={}, progress={}),
        dual=SimpleNamespace(s=dual.start_day(day, {})),
        snapshot={"stamp": w.open.isoformat()},
        CONFIG={"version": "9.0.0"},
        now=lambda: w.open,
        db=db,
    )
    return app, w


@pytest.mark.parametrize(
    ("market", "day", "minutes", "regular", "close"),
    [
        ("CN", "2026-12-30", 346, 240, "15:00"),
        ("HK", "2026-12-30", 431, 330, "16:00"),
        ("HK", "2026-12-24", 191, 150, "12:00"),
        ("US", "2026-12-24", 211, 210, "02:00"),
        ("US", "2026-12-29", 391, 390, "05:00"),
        ("US", "2026-07-15", 391, 390, "04:00"),
    ],
)
def test_sessions(market, day, minutes, regular, close):
    w = n.session(market, day)
    c = n.Audit(w).coverage(w.final)
    assert c["observed"] == 0
    assert c["total"] == c["elapsed"] == minutes
    assert c["regular"] == regular
    assert w.close.strftime("%H:%M") == close
    assert not w.regular(w.close)
    assert n.session(market, "2026-12-26") is None


def test_receipt_between_polls_cross_year_and_missing_ledger():
    app, w = engine("2026-12-31", "US")
    audit = n.Audit(w)
    seen = n.parse("2027-01-01T00:00:03+08:00")
    plan = {
        "day": w.day,
        "code": "usBRK-B",
        "phase": "target",
        "entry": 20,
        "stop": 18,
        "target": 24,
        "seen": seen.isoformat(),
        "last": 24.5,
        "created": w.open.isoformat(),
        "triggerQuote": {"seen": "2026-12-31T10:59:59-05:00", "last": 21},
    }
    audit.plan(plan, seen)
    audit.reconcile(app.db, seen)
    assert len([i for i in audit.s["issues"] if "缺入库" in i]) == 2
    app.db.execute("pragma query_only=off")
    app.db.executemany(
        "insert into alerts(day,k,stamp,msg) values(?,?,?,?)",
        [
            (w.day, "scan82-usBRK-B-triggered", "01-01 00:00:01", "A · 突破 21 · B"),
            (w.day, "scan82-usBRK-B-target", "01-01 00:00:05", "A · 止盈 24.5 · B"),
            (w.day, "scan82-sh600000-triggered", "12-31 10:00:00", "other market"),
            ("2027-01-01", "scan82-usBRK-B-stop", "01-01 00:00:06", "other day"),
        ],
    )
    app.db.execute("pragma query_only=on")
    audit.reconcile(app.db, seen + timedelta(seconds=3))
    e = audit.s["events"]
    assert e["verified"] == e["recomputed"] == 2 and e["maxSec"] == 2
    assert e["target"] == 1 and e["stop"] == 0
    assert not audit.s["faults"]
    assert not any("入库" in i for i in audit.s["issues"])
    app.db.execute("pragma query_only=off")
    app.db.execute("update alerts set msg='A · 突破 22 · B' where k like '%triggered'")
    audit.reconcile(app.db, seen + timedelta(seconds=4))
    assert audit.s["events"]["verified"] == 1
    assert any("不符" in i for i in audit.s["issues"])


def test_refill_lock_integrity_and_missed_entry():
    _, w = engine("2026-12-30")
    audit = n.Audit(w)
    p = {
        "code": "sz000001",
        "day": w.day,
        "entry": 10,
        "stop": 9,
        "target": 12,
        "phase": "watch",
        "created": (w.open - timedelta(seconds=10)).isoformat(),
        "last": 10.01,
        "seen": w.open.isoformat(),
    }
    audit.plan(p, w.open)
    assert "scan82-sz000001-triggered" in audit.s["expected"]
    assert any("阶段复算" in text for text in audit.s["faults"])
    second = w.open + timedelta(seconds=4)
    audit.plan(
        dict(p, phase="invalid", stop=8, seen=second.isoformat(), last=7), second
    )
    assert "sz000001 锁价漂移" in audit.s["faults"]
    third = second + timedelta(seconds=10)
    audit.plan(
        dict(p, code="sz000002", created=third.isoformat(), seen=None, last=None), third
    )
    assert n.refills(audit.s["plans"]) == ([["sz000001", "sz000002", 10]], [])


def test_v1_same_scope_and_repeated_notices():
    app, w = engine("2026-12-30")
    audit = n.Audit(w)
    dt = w.open + timedelta(hours=1, minutes=50)
    code = "sh600000"
    v = app.dual.s
    v["orders"] = [
        {"code": code, "side": "买", "time": "10:45:00", "reason": "B1", "price": 10}
    ]
    v["alerts"] = [
        {"id": 0, "sent": True, "repeat": True},
        {"id": 1, "sent": False, "repeat": False},
    ]
    audit.dual(v, dt)
    assert audit.s["v1"]["notices"] == ["v1-0-0", "v1-0-1"]
    for symbol in (code, "sh688001", "bj920001"):
        audit.enter("original", symbol, dt.isoformat(), 11)
    assert list(audit.s["paths"]["original"]) == [code]
    audit.price(code, (w.close - n.MINUTE).isoformat(), 14, w.close)
    audit.reconcile(app.db, w.close)
    assert audit.s["comparison"]["v1"]["closed"] == 0
    audit.quotes(
        {code: {"stamp": w.close.isoformat(), "px": 12, "volume": 20}}, w.close
    )
    audit.reconcile(app.db, w.final)
    assert audit.s["comparison"]["v1"]["meanPct"] == 20
    assert audit.s["comparison"]["original"]["meanPct"] == 9.091
    assert "V1 竞价定档或两轮筛选缺失" in audit.s["issues"]


def test_engine_and_observation_gaps_separate():
    app, w = engine("2026-12-30")
    audit = n.Audit(w)
    for offset in range(0, 41, 2):
        audit.sample(app, w.open + timedelta(seconds=offset))
    assert not audit.s["gaps"]
    assert len(audit.s["engineGaps"]) == 1
    audit.sample(app, w.ranges[1][0])
    assert audit.s["gaps"]
    assert len(audit.s["engineGaps"]) == 1
    counts = audit.coverage(w.final)
    assert counts["engine"] == 1 and counts["fresh"] == 0


def test_bad_callback_isolated_and_rank_check(monkeypatch):
    _, w = engine("2026-12-30")
    dt = w.open + timedelta(minutes=2)
    keys = [f"sh60000{i}" for i in range(8)]
    state = {"directory82-CN": {"date": w.day, "keys": keys}}
    calls = []

    def broken(m, basis, rows, now):
        calls.append((m, basis))
        raise OSError("injected")

    app = SimpleNamespace(
        get=state.get, put=state.__setitem__, now=lambda: dt, audit_quotes=broken
    )
    scanner = universe.Scanner(app)
    rows = {
        k: {
            "code": k,
            "market": "CN",
            "name": k,
            "px": 10,
            "volume": 10000,
            "amount": 2e8,
            "hi": 10.1,
            "lo": 9,
            "change": 4,
            "stamp": dt.isoformat(),
        }
        for k in keys
    }
    monkeypatch.setattr(universe, "quotes", AsyncMock(return_value=rows))
    asyncio.run(scanner.scan(None, "CN"))
    assert calls == [("CN", w.day)]
    r = scanner.results["CN"]
    assert len(r["plans"]) == 5 and n.check_rank(r) is None
    assert n.check_rank(dict(r, nextUp=r["nextUp"][::-1])) == "候补次序不符"
    assert n.check_rank(dict(r, leaders=r["leaders"][::-1])) == "排名顺序异常"
    r["plans"][0]["entry"] += 1
    assert n.check_rank(r) == "初始锁价不符"


@pytest.mark.parametrize("market,prefix", [("CN", "sh60"), ("HK", "hk0"), ("US", "us")])
def test_rank_proof_after_top_ten_have_exited(monkeypatch, market, prefix):
    w = n.session(market, "2026-12-30")
    dt = w.open + timedelta(minutes=10)
    rows = {}
    for i in range(20):
        k = f"{prefix}{i:04}"
        rows[k] = {
            "code": k,
            "market": market,
            "name": k,
            "px": 10,
            "volume": 10000,
            "amount": 2e8,
            "hi": 10.1,
            "lo": 9,
            "change": 4,
            "stamp": dt.astimezone(universe.feeds.tz(market)).isoformat(),
        }
    keys = list(rows)
    ended = [
        dict(
            universe.make_plan(universe.screen(rows[k]), w.day, w.open),
            phase="invalid",
            seen=(dt - n.MINUTE).isoformat(),
            last=8,
        )
        for k in keys[:10]
    ]
    state = {
        "directory82-" + market: {"date": w.day, "keys": keys},
        "market82": {market: {"day": w.day, "plans": [], "ended": ended}},
    }
    app = SimpleNamespace(get=state.get, put=state.__setitem__, now=lambda: dt)
    scanner = universe.Scanner(app)
    monkeypatch.setattr(universe, "quotes", AsyncMock(return_value=rows))
    asyncio.run(scanner.scan(None, market))
    result = scanner.results[market]
    assert [r["code"] for r in result["leaders"]] == keys[:10]
    assert [p["code"] for p in result["plans"]] == keys[10:15]
    assert [r["code"] for r in result["rankTail"]] == keys[10:15]
    assert [r["code"] for r in result["nextUp"]] == keys[15:]
    audit = n.Audit(w)
    audit.batch(result, dt)
    assert not audit.s["faults"]
    assert audit.s["scans"][-1]["rankTail"] == result["rankTail"]
    assert "无法复算" in n.check_rank(dict(result, rankTail=[]))
    assert n.check_rank(dict(result, rankTail=result["rankTail"][::-1])) == "排名顺序异常"
    result["plans"][-1]["stop"] += 0.01
    assert n.check_rank(result) == "初始锁价不符"


def test_reboot_and_auto_close_after_us_midnight(tmp_path):
    app, w = engine("2026-12-29", "US")
    path = tmp_path / w.day / "US.json"
    asyncio.run(n.Monitor(app, tmp_path).poll(w.open))
    snap = json.loads((tmp_path / "status.json").read_text())
    assert snap["markets"]["US"]["engineFresh"] and not snap["errors"]
    assert not json.loads(path.read_text())["final"]
    asyncio.run(n.Monitor(app, tmp_path).poll(w.close - n.MINUTE))
    assert json.loads(path.read_text())["samples"] == 2
    asyncio.run(n.Monitor(app, tmp_path).poll(w.final))
    final = json.loads(path.read_text())
    assert final["final"] and final["coverage"]["observed"] == 2
    assert "分钟记录缺口" in final["issues"] and "次日扫描待确认" in final["issues"]
    assert "收盘复核" in path.with_suffix(".md").read_text()
    (path.parent / "other.txt").write_text("unrelated")
    n.recover(tmp_path, date(2027, 1, 31))
    assert not path.exists() and (path.parent / "other.txt").exists()


def test_audit_write_failure_isolated_and_recovers(monkeypatch, tmp_path):
    app, w = engine("2026-12-29", "US")
    monitor = n.Monitor(app, tmp_path)
    real = n.persist

    def fail(*args):
        raise OSError("injected disk error")

    monkeypatch.setattr(n, "persist", fail)
    asyncio.run(monitor.poll(w.open))
    assert monitor.errors == {f"{w.day}/US": "OSError"}
    assert app.db.total_changes == 0
    monkeypatch.setattr(n, "persist", real)
    asyncio.run(monitor.poll(w.open + timedelta(seconds=8)))
    state = json.loads((tmp_path / w.day / "US.json").read_text())
    assert not monitor.errors and state["samples"] == 2
    assert not json.loads((tmp_path / "status.json").read_text())["errors"]


def test_trace_limit_does_not_drop_reconciliation(monkeypatch, tmp_path):
    monkeypatch.setattr(n, "LIMIT", 4)
    assert not n.persist(tmp_path, "US", '{"verified":15}', "audit", b"01234")
    assert not (tmp_path / "US.jsonl").exists()
    obj = json.loads((tmp_path / "US.json").read_text())
    assert obj == {"verified": 15, "traceTruncated": True}


def test_no_duplicate_market_after_abrupt_restart(tmp_path):
    app, w = engine("2026-12-29", "US")
    monitor = n.Monitor(app, tmp_path)
    asyncio.run(monitor.poll(w.open))
    asyncio.run(monitor.poll(w.open + timedelta(hours=3)))
    restart = n.Monitor(app, tmp_path)
    asyncio.run(restart.poll(w.open + timedelta(hours=3, seconds=8)))
    assert list(restart.books) == [("US", w.day)]
    assert not restart.errors
    assert restart.books["US", w.day].s["samples"] == 3
