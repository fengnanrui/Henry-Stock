"""Legacy mock test support. Excluded from the desktop runtimes and APK."""

import hashlib
import re
import time
from datetime import datetime
from decimal import Decimal
from uuid import UUID


import tickets

HOST = {
    "paper": "https://paper-api.alpaca.markets/v2",
}
DATA = "https://data.alpaca.markets/v2"
D = Decimal


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def amount(n):
    x = D(str(n))
    require(x.is_finite(), "无效金额")
    return x


def fresh(stamp):
    dt = datetime.fromisoformat(stamp)
    return dt.tzinfo is not None and -2 <= time.time() - dt.timestamp() <= 30


def verify_order(o, t):
    require(
        o["client_order_id"] == t["cid"]
        and o["symbol"] == t["symbol"]
        and o["side"] == t["side"]
        and amount(o["qty"]) == t["qty"]
        and amount(o["limit_price"]) == amount(t["price"])
        and o["time_in_force"] == "day"
        and o["type"] == "limit"
        and o.get("extended_hours") is False,
        "回执与草稿不符，请在券商端核实",
    )
    UUID(o["id"])
    require(
        re.fullmatch("[a-z_]{1,40}", o["status"])
        and 0 <= amount(o["filled_qty"]) <= t["qty"],
        "回执异常",
    )
    if amount(o["filled_qty"]) > 0:
        require(amount(o["filled_avg_price"]) > 0, "成交均价缺失")


class Broker:
    def __init__(self, db, client, mode, cap):
        self.db, self.client, self.mode, self.cap = db, client, mode, amount(cap)
        self.base = HOST[mode]

    def get(self, path, **params):
        r = self.client.get(self.base + path, params=params)
        r.raise_for_status()
        return r.json()

    def identify(self, t):
        require(
            t["mode"] == self.mode and re.fullmatch("gc[0-9a-f]{32}", t["cid"]),
            "环境或编号不符",
        )
        total = tickets.validate(
            t["symbol"], t["side"], t["qty"], t["price"], t["mode"]
        )
        a = self.get("/account")
        token = hashlib.sha256(str(UUID(a["id"])).encode()).hexdigest()
        require(not t["account"] or t["account"] == token, "账户不一致")
        return a, token, total

    def check(self, t):
        require(
            t["state"] == "draft"
            and 0 <= time.time() - t["created"] <= tickets.DURATION,
            "草稿失效",
        )
        a, token, total = self.identify(t)
        require(0 < total <= self.cap, "超过单笔名义金额上限")
        require(
            a["status"] == "ACTIVE"
            and a["currency"] == "USD"
            and all(
                a[k] is False
                for k in [
                    "account_blocked",
                    "trading_blocked",
                    "trade_suspended_by_user",
                ]
            ),
            "账户不可交易",
        )
        symbol = t["symbol"]
        asset = self.get("/assets/" + symbol)
        require(
            asset["symbol"] == symbol
            and asset["class"] == "us_equity"
            and asset["tradable"] is True
            and asset["status"] == "active"
            and asset["exchange"]
            in {"NYSE", "NASDAQ", "ARCA", "AMEX", "BATS", "NYSEARCA"},
            "仅限可交易的美国上市证券",
        )
        orders = self.get("/orders", status="open", limit=500)
        require(orders == [], "账户有其他在途委托，请先核对")
        pos = self.get("/positions")
        require(
            isinstance(pos, list)
            and all(
                p["side"] == "long" and p["asset_class"] == "us_equity" for p in pos
            ),
            "仅支持多头股票账户",
        )
        if t["side"] == "buy":
            require(
                min(amount(a["cash"]), amount(a["buying_power"])) >= total,
                "现金或购买力不足",
            )
        else:
            require(
                any(
                    p["symbol"] == symbol
                    and min(amount(p["qty_available"]), amount(p["qty"])) >= t["qty"]
                    for p in pos
                ),
                "可卖多头持仓不足",
            )
        r = self.client.get(
            DATA + "/stocks/" + symbol + "/trades/latest", params={"feed": "iex"}
        )
        r.raise_for_status()
        data = r.json()
        trade = data["trade"]
        ref = amount(trade["p"])
        clock = self.get("/clock")
        require(
            clock["is_open"] is True
            and fresh(clock["timestamp"])
            and datetime.fromisoformat(clock["next_close"]).timestamp()
            > time.time() + 60,
            "美股休市、即将收盘或时钟异常",
        )
        require(
            data["symbol"] == symbol
            and fresh(trade["t"])
            and ref > 0
            and abs(amount(t["price"]) / ref - 1) <= D(".02"),
            "IEX 成交过期或限价偏离超过 2%",
        )
        return token, total, ref

    def submit(self, t, ask):
        token, total, ref = self.check(t)
        label = f"{self.mode.upper()} {t['side'].upper()} {t['symbol']} {t['qty']} @ {t['price']} {token[-6:]}"
        start = time.monotonic()
        require(
            ask(
                f"账户指纹尾号 {token[-6:]} · IEX {ref} · 限价名义金额 USD {total} · DAY\n逐字输入确认，否则退出\n{label}\n> "
            )
            == label,
            "已放弃",
        )
        require(
            self.check(t)[0] == token and time.monotonic() - start <= 60,
            "确认已过期或账户变更",
        )
        payload = {
            "symbol": t["symbol"],
            "qty": str(t["qty"]),
            "side": t["side"],
            "type": "limit",
            "limit_price": t["price"],
            "time_in_force": "day",
            "extended_hours": False,
            "client_order_id": t["cid"],
            "position_intent": "buy_to_open" if t["side"] == "buy" else "sell_to_close",
        }
        tickets.claim(self.db, t, token)
        r = self.client.post(self.base + "/orders", json=payload)
        r.raise_for_status()
        return self.record(t, r.json())

    def record(self, t, o):
        verify_order(o, t)
        with self.db:
            self.db.execute(
                """UPDATE tickets SET state=?,filled=?,avg=?,updated=? WHERE cid=?
               AND state NOT IN ('filled','expired','rejected','canceled') AND CAST(filled AS REAL)<=?""",
                (
                    o["status"],
                    str(o["filled_qty"]),
                    o.get("filled_avg_price"),
                    int(time.time()),
                    t["cid"],
                    float(o["filled_qty"]),
                ),
            )
        return tickets.read(self.db, t["cid"])

    def lookup(self, t, cancel=False, ask=None):
        require(t["account"] is not None, "尚未向券商提交")
        self.identify(t)
        o = self.get("/orders:by_client_order_id", client_order_id=t["cid"])
        saved = self.record(t, o)
        if cancel:
            require(
                saved["state"]
                in {"new", "accepted", "partially_filled", "pending_new"},
                "当前不可撤单",
            )
            phrase = f"CANCEL {self.mode.upper()} {t['symbol']} {t['cid'][-8:]}"
            require(
                ask(f"已成交 {saved['filled']} 股。输入 {phrase} 申请撤销剩余委托\n> ")
                == phrase,
                "未申请撤单",
            )
            response = self.client.delete(self.base + "/orders/" + str(UUID(o["id"])))
            response.raise_for_status()
            print("撤单请求已发出，须继续查单确认，期间仍可能成交。")
            return self.lookup(tickets.read(self.db, t["cid"]))
        return saved
