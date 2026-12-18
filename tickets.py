"""Shared local order journal. This module has no broker credentials or network access."""

import re
import time
import uuid
from decimal import Decimal

DURATION = 300


def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS tickets (
        cid TEXT PRIMARY KEY, mode TEXT NOT NULL, symbol TEXT, side TEXT,
        qty INTEGER, price TEXT, created INTEGER, state TEXT,
        account TEXT, filled TEXT, avg TEXT, updated INTEGER)""")


def validate(symbol, side, qty, price, mode):
    if (
        not re.fullmatch("[A-Z]{1,6}", symbol)
        or mode not in ("paper", "live", "local")
        or side not in ("buy", "sell")
        or type(qty) is not int
        or not 1 <= qty <= 10000
        or not re.fullmatch(r"[1-9][0-9]{0,5}(?:\.[0-9]{1,2})?", price)
    ):
        raise ValueError(
            "仅支持美元限价至少 1 元、最多两位小数，股数为正整数且不超过一万"
        )
    return Decimal(price) * qty


def create(db, mode, symbol, side, qty, price):
    validate(symbol, side, qty, price, mode)
    cid = "gc" + uuid.uuid4().hex
    stamp = int(time.time())
    with db:
        db.execute(
            "INSERT INTO tickets VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                cid,
                mode,
                symbol,
                side,
                qty,
                price,
                stamp,
                "draft",
                None,
                "0",
                None,
                stamp,
            ),
        )
    return cid


def recent(db, mode=None):
    c = db.execute(
        """SELECT cid,mode,symbol,side,qty,price,created,state,filled,avg,updated
        FROM tickets WHERE (? IS NULL OR mode=?) ORDER BY rowid DESC LIMIT ?""",
        (mode, mode, 50 if mode is None else -1),
    )
    return [dict(zip([k[0] for k in c.description], r)) for r in c]


def read(db, cid):
    c = db.execute("SELECT * FROM tickets WHERE cid=?", (cid,))
    r = c.fetchone()
    if not r:
        raise ValueError("未找到草稿")
    return dict(zip([k[0] for k in c.description], r))


def discard(db, cid):
    with db:
        if not db.execute(
            "UPDATE tickets SET state='discarded',updated=? WHERE cid=? AND state='draft'",
            (int(time.time()), cid),
        ).rowcount:
            raise ValueError("仅能作废未提交的草稿")


def claim(db, t, account):
    # Commit uncertainty BEFORE the network call. Lost responses must never be retried.
    with db:
        db.execute("BEGIN IMMEDIATE")
        current = read(db, t["cid"])
        if (
            current != t
            or t["state"] != "draft"
            or not 0 <= time.time() - t["created"] <= DURATION
        ):
            raise ValueError("草稿已过期或已处理")
        if db.execute(
            """SELECT 1 FROM tickets WHERE mode=? AND account=? AND symbol=?
            AND state NOT IN ('filled','expired','rejected','canceled')""",
            (t["mode"], account, t["symbol"]),
        ).fetchone():
            raise ValueError("该标的有未完成委托，请先查单核对")
        db.execute(
            "UPDATE tickets SET account=?,state='unknown',updated=? WHERE cid=?",
            (account, int(time.time()), t["cid"]),
        )
