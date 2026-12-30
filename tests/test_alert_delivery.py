"""Exercise both 9.0 notification paths with the same Beijing timestamps."""

import asyncio
from datetime import datetime
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import threading
from types import SimpleNamespace

import pytest

from android.src.main.python import handset


NOW = "2027-01-01T00:00:02+08:00"
CASES = [
    ("12-31 23:59:58", "2026-12-31", True),
    ("01-01 00:00:01", "2026-12-31", True),  # US session, Beijing already Jan 1
    ("01-01 00:00:01", "2027-01-01", True),
    ("12-31 23:59:32", "2026-12-31", True),
    ("12-31 23:59:31", "2026-12-31", False),
    ("01-01 00:00:03", "2026-12-31", False),
    ("01-01 00:00:01", "2026-01-01", False),  # one year old
    ("12-31 23:59:58", "2025-12-31", False),
    ("01-01 00:00:01", "2026-12-30", False),
    ("01-01 00:00:01", "invalid", False),
    ("01-01 00:00:01", "2026-12-32", False),
    ("12-31 24:00:00", "2026-12-31", False),
    ("12-31 23:59:58", None, True),  # legacy four-column response
    ("12-31 23:59:30", None, False),
    ("not a time", "2026-12-31", False),
]


@pytest.fixture()
def desk():
    db = sqlite3.connect(":memory:")
    db.execute("create table alerts(id integer primary key, stamp, msg, k, day)")
    state = {"last": 0, "pending": 0}
    sent = []

    async def tick():
        return {"last": db.execute("select max(id) from alerts").fetchone()[0]}

    async def page(after, through):
        return [
            row if row[4] is not None else row[:4]
            for row in db.execute(
                "select * from alerts where id>? and id<=? order by id limit 100",
                (after, through),
            )
        ]

    fake = SimpleNamespace(
        tick=tick,
        db=db,
        alert_page=page,
        now=lambda: datetime.fromisoformat(NOW),
        put=lambda _, __: None,
    )

    def deliver(accept=True):
        def push(i, text):
            sent.append((i, text))
            return accept(i) if callable(accept) else accept

        callback = SimpleNamespace(push=push)
        asyncio.run(handset.deliver(fake, callback, state))

    yield db, state, sent, deliver
    db.close()


@pytest.mark.parametrize("stamp,day,expected", CASES)
def test_android_alert_age(desk, stamp, day, expected):
    db, state, sent, deliver = desk
    db.execute(
        "insert into alerts values (1, ?, 'buy', 'scan82-usT-triggered', ?)",
        (stamp, day),
    )
    deliver()
    deliver()
    assert state == {"last": 1, "pending": 0}
    assert len(sent) == 1 and (sent[0][1] == "buy") == expected


def test_android_retries_unconfirmed_history_without_replaying_buy(desk):
    db, state, sent, deliver = desk
    db.execute(
        "insert into alerts values (1, '12-31 22:00:00', 'buy', 'scan82-usT-triggered', '2026-12-31')"
    )
    engine = threading.get_ident()
    workers = []

    def unconfirmed(_):
        workers.append(threading.get_ident())
        return False

    deliver(unconfirmed)
    assert workers and engine not in workers
    assert state == {"last": 0, "pending": 1}
    deliver()
    deliver()
    assert state == {"last": 1, "pending": 0}
    assert len(sent) == 2 and sent[0] == sent[1]
    assert "1 条历史信号" in sent[1][1] and "buy" not in sent[1][1]


@pytest.mark.parametrize("count", [2, 107])
def test_recovered_android_alerts_preserve_fresh_exit(desk, count):
    db, state, sent, deliver = desk
    db.executemany(
        "insert into alerts values (?, '12-31 22:00:00', 'stale', ?, '2026-12-31')",
        [(i, f"old-{i}") for i in range(1, count + 1)],
    )
    deliver(False)
    assert state == {"last": 0, "pending": count}
    db.executemany(
        "insert into alerts values (?, '12-31 23:59:58', ?, ?, '2026-12-31')",
        [
            (count + 1, "buy", "scan82-nas.device.usT-triggered"),
            (count + 2, "sell", "scan82-nas.device.usT-stop"),
        ],
    )
    deliver()
    deliver()
    assert sent[-1] == (count + 2, "sell")
    assert state == {"last": count + 2, "pending": 0}
    assert all(text not in ("buy", "stale") for _, text in sent)
    assert sum(text == "sell" for _, text in sent) == 1


@pytest.mark.parametrize("count", [10, 13, 101])
def test_simultaneous_live_alerts_are_not_an_expired_backlog(desk, count):
    db, state, sent, deliver = desk
    messages = [
        f"美股 · 自测 usT{i} · 卖出观察 · 止损 123.45 · 模拟计划 · NAS"
        for i in range(1, count + 1)
    ]
    db.executemany(
        "insert into alerts values (?, '01-01 00:00:01', ?, ?, '2026-12-31')",
        [
            (i, msg, f"scan82-nas.source.usT{i}-stop")
            for i, msg in enumerate(messages, 1)
        ],
    )
    deliver()
    deliver()
    assert state == {"last": count, "pending": 0}
    assert f"{count} 条新提醒" in sent[0][1]
    assert all(len(text.encode("utf-16-le")) <= 1024 * 2 for _, text in sent)
    assert [line for _, text in sent for line in text.splitlines()[1:]] == messages


def test_failed_group_retries_only_unconfirmed_alerts_with_full_nas_text(desk):
    db, state, sent, deliver = desk
    messages = [f"usT{i} · 卖出观察 · {'📈' * 110}止损 · NAS" for i in range(48)]
    db.executemany(
        "insert into alerts values (?, '01-01 00:00:01', ?, ?, '2026-12-31')",
        [
            (i, msg, f"scan82-nas.source.usT{i}-stop")
            for i, msg in enumerate(messages, 2)
        ],
    )
    db.executemany(
        "insert into alerts values (?, '12-31 19:00:00', 'expired', ?, '2026-12-31')",
        [(1, "before"), (50, "after")],
    )
    deliver(lambda _: len(sent) == 1)
    assert len(sent) == 2
    confirmed = sent[0][0]
    assert state == {"last": confirmed, "pending": 50 - confirmed}
    assert sent[0][1].splitlines()[1:] == messages[: confirmed - 1]
    sent.pop()  # Failed post. Only the first group reached Android.
    deliver()
    deliver()
    assert state == {"last": 50, "pending": 0}
    assert all(len(text.encode("utf-16-le")) <= 1024 * 2 for _, text in sent)
    assert [
        line
        for _, text in sent
        for line in text.splitlines()
        if line.endswith(" · NAS")
    ] == messages


def test_oversized_burst_resumes_at_last_posted_group(desk):
    db, state, sent, deliver = desk
    messages = [f"usT{i} · {'x' * 2100} · NAS" for i in range(10)]
    db.executemany(
        "insert into alerts values (?, '01-01 00:00:01', ?, ?, '2026-12-31')",
        [(i, msg, f"nas-{i}") for i, msg in enumerate(messages, 1)],
    )
    deliver()
    assert state["last"] == len(sent) == 8
    deliver()
    assert state["last"] == len(sent) == 10
    assert [text.splitlines()[-1] for _, text in sent] == messages


def test_lock_screen_status_distinguishes_source_and_delivery():
    assert "本机监测中" in handset.watch_status({"old": False}, 0)
    source = dict(mode="nas", connected=False, stale=True)
    tick = dict(nas=source)
    assert "未连通 NAS" in handset.watch_status(tick, 0)
    source.update(connected=True)
    assert "暂停" in handset.watch_status(tick, 0)
    source.update(stale=False)
    assert "NAS 已连接" in handset.watch_status(tick, 0)
    assert "未送达" in handset.watch_status(tick, 1)


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node")
def test_web_alert_age_in_both_page_formats():
    # Run the actual sync() with the small UI and paging adapter it needs.
    js = Path("static/app.js").read_text(encoding="utf-8")
    sync = js[js.index("function notify()") : js.index("async function refresh()")]
    harness = """
const log = [], phone = null, $ = () => ({}), markets = {};
const window = { Notification: {permission: "granted"} };
function Notification(t, {body}) {log.push(body);}
function toast() {}
let lastId, S, page, state, busy = false;
async function api(path) {return path==="state" ? state : page;}
"""
    verify = """
async function run() {
  for (const paged of [false,true]) {
    for (const [clock, day, ok] of cases) {
      log.length=0;
      lastId=1;
      page=[[102, clock, "buy", "scan82-usT-triggered"]];
      const recent = [102, clock, "buy", null, null];
      if (day !== null) { recent.push(day); page[0].push(day); }
      state = {log: Array(paged ? 100 : 1).fill(recent), alertNow: reference};
      await sync();
      await sync();
      if (log.length!==1 || (log[0]==="buy")!==ok)
        throw Error(JSON.stringify({paged,clock,day,ok,log}));
    }
  }
}
run().catch(e => {console.error(e); process.exitCode = 1;});
"""
    subprocess.run(
        ["node", "-"],
        input=harness
        + Path("static/nas.js").read_text(encoding="utf-8")
        + sync
        + f"const cases={json.dumps(CASES)}, reference={json.dumps(NOW)};"
        + verify,
        text=True,
        check=True,
        timeout=10,
    )
