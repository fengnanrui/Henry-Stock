import json
from datetime import datetime

from config import CONFIG
from execution import jobs, ledger, match, reconcile, stats
from feeds import market


def pack(o):
    return json.dumps(o, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def rule_hit(r, quote, dt, track):
    """Count uninterrupted provider time, not number of polls."""
    t = datetime.fromisoformat(quote["stamp"])
    m = t.hour * 100 + t.minute
    kind = r.get("kind", "range")
    v = quote["px"]
    ok = r.get("start", 0) <= m < r.get("end", 2400)
    if kind == "above":
        ok &= v >= r["lo"]
    elif kind == "below":
        ok &= v <= r["hi"]
    elif kind != "time":
        ok &= r["lo"] <= v <= r["hi"]
    if not ok or (dt - t).total_seconds() > CONFIG["alerts"]["fresh"] or t > dt:
        track.clear()
        return False
    ts = t.timestamp()
    if (
        not track
        or not 0 <= ts - track["last"] < CONFIG["alerts"]["fresh"]
        or not 0 <= dt.timestamp() - track.get("poll", 0) <= 10
    ):
        track.clear()
        track["first"] = ts
    track["poll"] = dt.timestamp()
    track["last"] = ts
    return ts - track["first"] >= 60 * r.get("minutes", 0)


class Store:
    def __init__(self, db):
        self.db = db
        db.executescript("""
        CREATE TABLE IF NOT EXISTS archive(id INTEGER PRIMARY KEY, kind TEXT, day TEXT, stamp TEXT, payload TEXT);
        CREATE INDEX IF NOT EXISTS archive_kind ON archive(kind,day,id);
        CREATE TABLE IF NOT EXISTS evidence(id INTEGER PRIMARY KEY,day TEXT,rule TEXT,stamp REAL,level TEXT,payload TEXT);
        CREATE INDEX IF NOT EXISTS evidence_day ON evidence(day,rule,stamp);
        CREATE TABLE IF NOT EXISTS matches(nonce TEXT PRIMARY KEY, payload TEXT);
        """)
        self.tracks = {}
        self.previous = set()
        self.lastminute = None

    def add(self, kind, day, dt, x):
        with self.db:
            return self.db.execute(
                "insert into archive(kind,day,stamp,payload) values(?,?,?,?)",
                (kind, day, dt.isoformat(), pack(x)),
            ).lastrowid

    def list(self, kind, n=100):
        return self.db.execute(
            "select id,day,stamp from archive where kind=? order by id desc limit ?",
            (kind, n),
        ).fetchall()

    def read(self, kind, day=None, i=None):
        params = [kind]
        sql = "select id,payload from archive where kind=?"
        for key, val in [("day", day), ("id", i)]:
            if val is not None:
                sql += " and " + key + "=?"
                params.append(val)
        r = self.db.execute(sql + " order by id desc limit 1", params).fetchone()
        return {**json.loads(r[1]), "id": r[0]} if r else None

    def fills(self):
        return [
            json.loads(v)
            if v
            else {
                "stamp": t,
                "code": k,
                "qty": n,
                "px": p,
                "source": s,
                "fee": 0,
                "rule": "legacy",
            }
            for t, k, n, p, s, v in self.db.execute(
                "select f.stamp,f.code,f.qty,f.px,f.source,m.payload from fills f left join matches m on m.nonce=f.nonce order by f.id"
            )
        ]

    def book(self, dt):
        fills = self.fills()
        a = ledger(fills, dt.date().isoformat())
        a["fills"] = [
            [
                f[k]
                for k in (
                    "stamp",
                    "code",
                    "qty",
                    "px",
                    "source",
                    "fee",
                    "rule",
                    "requested",
                )
            ]
            if "requested" in f
            else [f[k] for k in ("stamp", "code", "qty", "px", "source", "fee", "rule")]
            + [f["qty"]]
            for f in fills[::-1][:100]
        ]
        return a

    def trade(self, nonce, k, n, r, dt, rule, version, why=""):
        if self.db.execute("select 1 from fills where nonce=?", (nonce,)).fetchone():
            return
        f = match(k, n, r, dt, self.book(dt))
        f.update(rule=rule, version=version, why=why, quote=r, model=CONFIG["version"])
        with self.db:
            self.db.execute(
                "insert into fills(nonce,stamp,code,qty,px,source) values(?,?,?,?,?,?)",
                (nonce, f["stamp"], k, f["qty"], f["px"], f["source"]),
            )
            self.db.execute("insert into matches values(?,?)", (nonce, pack(f)))
            if rule == "override":
                self.db.execute(
                    "insert into archive(kind,day,stamp,payload) values('violation',?,?,?)",
                    (dt.date().isoformat(), dt.isoformat(), pack(f)),
                )
        return f

    def auto(self, dt, s, rows, version):
        day = dt.date().isoformat()
        done = {
            (f["code"], f["rule"])
            for f in self.fills()
            if f["stamp"][:10] == day
            and (f["qty"] == f.get("requested") or f["rule"].startswith("reduce"))
        }
        for _, k, n, rule in jobs(s, rows, self.book(dt), dt, done):
            r = rows[k]
            if (
                not 0
                <= (dt - datetime.fromisoformat(r["stamp"])).total_seconds()
                <= CONFIG["alerts"]["fresh"]
            ):
                continue
            nonce = f"auto-{day}-{rule}-{k}-{r['stamp']}"
            try:
                if not n:
                    raise ValueError("预算不足一手或已达目标权重")
                f = self.trade(nonce, k, n, r, dt, rule, version)
                if f and rule == "first":
                    return True
            except ValueError as exc:
                s["events"]["skip-" + rule + k] = r["name"] + " · " + str(exc)
        return False

    def signals(self, dt, s, q, h, rows, rules, opened, version, extra=()):
        day = dt.date().isoformat()
        candidates = list(extra)
        for k, v in s["events"].items():
            lvl = (
                "红"
                if k in ("lost", "reduce", "down", "star") or "止损" in k
                else ("黄" if k.startswith("skip") or "目标" in k else "橙")
            )
            pri = (
                0
                if k in ("branch", "reduce", "lost")
                else 1
                if k in ("down", "star", "cy", "noon", "amount")
                else 2
            )
            candidates.append((pri, k, lvl, v, None))
        for k, r in rules.items():
            quote = rows.get(k)
            track = self.tracks.setdefault(k, {})
            if not quote or not opened[market(k)] or not quote["volume"]:
                track.clear()
                continue
            if rule_hit(r, quote, dt, track):
                candidates.append(
                    (
                        3,
                        k + pack(r),
                        r.get("level", "黄"),
                        f"{quote['name']} {quote['px']} · 自设条件满足",
                        {"condition": r, "quote": quote, "run": track.copy()},
                    )
                )
        if (
            opened.get("CN")
            and s["branch"] in ("破位", "守住")
            and self.lastminute != dt.strftime("%Y%m%d%H%M")
        ):
            self.lastminute = dt.strftime("%Y%m%d%H%M")
            for w in s["windows"]:
                if w["status"] in ["已触发", "未满足", "未定向"]:
                    self.add(
                        "window",
                        day,
                        dt,
                        {
                            "window": w,
                            "stamp": dt.isoformat(),
                            "quote": q,
                            "version": version,
                        },
                    )
        current = set()
        for priority, key, level, msg, custom in sorted(candidates):
            d = (
                datetime.fromisoformat(custom["quote"]["stamp"]).date().isoformat()
                if custom
                else day
            )
            current.add((d, key))
            if (d, key) in self.previous:
                continue
            last = self.db.execute(
                "select max(stamp) from evidence where day=? and rule=?", (d, key)
            ).fetchone()[0]
            if last and (
                dt.timestamp() - last < CONFIG["alerts"]["cooldown"] or key == "branch"
            ):
                continue
            if (
                self.db.execute(
                    "select count(*) from evidence where day=?", (d,)
                ).fetchone()[0]
                >= CONFIG["alerts"]["daily"]
            ):
                continue
            reason = {
                "rule": key,
                "priority": priority,
                "stamp": dt.isoformat(),
                "level": level,
                "msg": msg,
                "version": version,
                "branch": s["branch"],
                "at": s["at"],
                "quote": q,
                "checks": s["checks"],
                "windows": s["windows"],
                "custom": custom,
                "providers": {k: v.get("provider") for k, v in rows.items() if k in q},
                "inputTimes": {k: v["stamp"] for k, v in rows.items() if k in q},
                "history": {k: v for k, v in h.items() if k <= 1015},
                "confidence": "规则命中，非收益概率",
                "risk": "采样间可能穿越价位，限价与流动性可能使计划无法成交",
            }
            with self.db:
                i = self.db.execute(
                    "insert into evidence(day,rule,stamp,level,payload) values(?,?,?,?,?)",
                    (d, key, dt.timestamp(), level, pack(reason)),
                ).lastrowid
                self.db.execute(
                    "insert into alerts(day,k,stamp,msg) values(?,?,?,?)",
                    (d, "v2-" + str(i), dt.strftime("%m-%d %H:%M:%S"), msg),
                )
        self.previous = current

    def review(self, day, close, s, dt):
        report = self.read("report", day)
        keys = [
            a[0]
            for a in self.db.execute("select rule from evidence where day=?", (day,))
        ]
        result = reconcile(
            day,
            self.fills(),
            close,
            keys,
            s["branch"],
            None,
            (report or {}).get("scenarios"),
        )
        windows = [
            json.loads(x[0])
            for x in self.db.execute(
                "select payload from archive where day=? and kind='window' order by id",
                (day,),
            )
        ]
        result.update(
            stamp=dt.isoformat(),
            closing=close,
            version=(report or {}).get("id"),
            windows=windows,
        )
        self.add("review", day, dt, result)
        return result

    def audit(self):
        reviews = [
            self.read("review", day)
            for day in sorted({r[1] for r in self.list("review", 365)})
        ]
        return {
            "reviews": reviews,
            "stats": stats(reviews, self.fills()),
            "violations": [
                self.read("violation", i=x[0]) for x in self.list("violation")
            ],
            "disciplines": [
                self.read("discipline", i=x[0]) for x in self.list("discipline")
            ],
            "plans": self.list("plan"),
            "versions": self.list("report"),
            "fills": self.fills()[::-1][:200],
        }
