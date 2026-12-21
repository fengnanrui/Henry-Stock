"""Shared scheduled plan for embedded and desktop clients. No brokerage API."""

import asyncio
import logging
import math
import time
from datetime import datetime

import feeds
import manual as m
import pulse
import capital
from config import SH, SZ
from plan import decision


class Desk:
    def __init__(self, a):
        self.a = a
        self.data = a.get("market7", {})
        self.collector = pulse.Collector(self.data)
        self.current = a.get("day7", {})
        self.fresh_session = False
        self.lock = a.get("lock7", {})
        self.charts = a.get("charts7", {})
        self.last = 0
        self.notice = {}
        self.wake = asyncio.Event()
        self.rev = 0
        self.basis = a.get("basis7", {})
        self.checked = a.get("checked7", "")
        self.auctions = a.get("auctions7", {})
        self.capital = capital.Router(self)
        self.error = ""
        self.universe = list(self.current.get("universe", []))
        self.intraday = list(self.current.get("intradayPool", []))
        self.discovered = list(self.current.get("discovered", []))
        self.rotation = self.current.get("rotation", {})
        self.scanning = False
        self.scan_info = self.current.get("scanInfo", {})
        self.cashflows = a.get("funds7", {})
        self.lines = a.get("levels7", {})
        self.evidence = a.get("evidence7", {})
        self.stops = a.get("stop7", {})
        self.journal = a.get("journal7", {})
        self.alerts = a.get("events7", {})
        self.reports = a.get("versions7", [])
        self.equity = a.get("equity7", {})
        self.automation = a.get("simulate7")

    def save(self, key, val):
        self.a.put(key + "7", val)

    def keys(self):
        return list(
            dict.fromkeys(
                self.universe
                + self.intraday
                + list(self.lines.get("stocks", {}))
                + list(self.a.get("rules", {}))
            )
        )

    def feed_day(self, dt):
        today, prev, before = pulse.dates(dt)
        return today, prev, before

    def update_universe(self, day, dt):
        # The ranking feed resets before the auction. Preserve the prior close
        # basket for this session, including on a restart, until lock takes over.
        t = self.a.hhmm(dt)
        same = self.current.get("day") == day
        today = day == str(dt.date())
        locked = self.lock.get("day") == day
        live = today and t >= 930
        preserve = same and today and t >= 900
        if not same:
            self.intraday = []
            self.discovered = []
            self.rotation = {}
        holds = [
            k
            for k, pos in self.a.ledger()["pos"].items()
            if pos["qty"] and pulse.code(k)
        ]
        protected = holds + [x["code"] for x in self.lock.get("chosen", []) if locked]
        self.universe = list(dict.fromkeys(self.universe + protected))
        self.scan_info = self.data.get("discovery", {})
        # The prior close remains the sole basis during the auction.
        if today and 900 <= t < 930 and (self.universe or locked):
            return
        scan = self.data.get("discovery")
        if scan and (not scan["read"] or scan["at"] != dt.isoformat()):
            return
        static = (
            set(getattr(self.a, "DEFAULT", []))
            | set(self.a.get("extra", []))
            | set(self.lines.get("stocks", {}))
            | set(protected)
            | set(self.a.get("rules", {}))
        )
        pool = self.data.get("pool", {})
        picks = [
            k for k in self.data.get("picks", []) if pulse.code(k) and k not in static
        ]
        if not picks and same and not live and not (scan and scan["complete"]):
            return
        if live:
            static.update(self.universe)
            picks = [k for k in picks if k not in static]
            # Keep verified leaders, then rotate the remaining research slots.
            # This also covers days with far more than 32 eligible stocks.
            leaders = [
                x["code"]
                for x in self.current.get("items", [])
                if x["code"] in picks and x["passed"] and x["confirmed"]
            ][:8]
            if scan and not scan["complete"]:
                leaders += [k for k in self.intraday if k in picks and k not in pool]
            ordered = sorted(picks, key=lambda k: self.rotation.get(k, ""))
            self.intraday = list(dict.fromkeys(leaders + ordered))[:32]
            self.rotation = {k: self.rotation.get(k, "") for k in picks}
            self.rotation.update({k: dt.isoformat() for k in self.intraday})
            selected = self.intraday
        elif not locked and not preserve:
            self.universe = list(dict.fromkeys(picks[:32] + protected))
            self.intraday = []
            selected = picks[:32]
        else:
            return
        self.discovered = [k for k in selected if k in pool] if scan else selected

    def discovery(self, dt, p):
        scan = p.get("scanInfo", {})
        at = scan.get("at")
        age = (dt - datetime.fromisoformat(at)).total_seconds() if at else None
        live = p["day"] == str(dt.date()) and self.a.hhmm(dt) >= 930
        stale = (
            not scan.get("read")
            or age is None
            or not 0 <= age <= (420 if live else 1800)
        )
        # During the auction show the retained basket, not an intraday ranking.
        auction = p["day"] == str(dt.date()) and 900 <= self.a.hhmm(dt) < 930
        stale = (
            stale
            or abs((dt - datetime.fromisoformat(p["stamp"])).total_seconds()) > 35
            or not self.fresh_session
            or bool(self.error)
            or self.a.snapshot.get("offline", True)
        )
        stocks = set(p.get("discovered", [])) - set(self.a.get("extra", []))
        items = [x for x in p["items"] if x["code"] in stocks]
        ref = p["day"] if live else p["prior"]

        def valid(x):
            return (
                not stale
                and x["confirmed"]
                and x["stamp"][:10] == ref
                and (live or x["stamp"][11:16] >= "15:00")
                and x["passed"]
                and x["flowSource"] != capital.PROXY
                and (x.get("flowStamp") or "")[:10] == ref
                and (
                    not live
                    or capital.morning_snapshot(
                        datetime.fromisoformat(x["flowStamp"]), dt
                    )
                    or (
                        m.fresh(self.a.snapshot.get("rows", {}).get(x["code"]), dt)
                        and capital.fresh(datetime.fromisoformat(x["flowStamp"]), dt)
                    )
                )
            )

        ranked = sorted(
            (x for x in items if valid(x)),
            key=lambda x: (
                x["grade"] in ("A", "S") and x["rr"] >= 3,
                x["intensity"] or 0,
                x["rr"],
            ),
            reverse=True,
        )
        return dict(
            **scan,
            stale=stale,
            auction=auction,
            running=self.scanning,
            selected=[x["code"] for x in items],
            leaders=[x["code"] for x in ranked[:5]],
            passed=len(ranked),
            pending=sum(not x["confirmed"] or None in x["tests"] for x in items),
        )

    async def loop(self, c):
        await self.a.first_poll.wait()
        nextdeep = 0
        while True:
            started = time.monotonic()
            dt = self.a.now()
            t = self.a.hhmm(dt)
            try:
                day, prev, _ = self.feed_day(dt)
                deep = (
                    time.monotonic() >= nextdeep
                    or self.wake.is_set()
                    or (
                        day == str(dt.date())
                        and 930 <= t < 1500
                        and self.scan_info.get("at", "") < day + "T09:30"
                    )
                    or self.current.get("day") != day
                    or day == str(dt.date())
                    and 815 <= t < 925
                    and self.checked != day
                )
                self.wake.clear()
                self.scanning = deep
                await self.collector.poll(c, dt, deep)
                self.save("market", self.data)
                if deep:
                    if day == str(dt.date()) and t >= 815:
                        self.checked = day
                        self.save("checked", day)
                    nextdeep = started + (180 if 915 <= t <= 1505 else 900)
                    if self.feed_day(self.a.now())[0] != day:
                        self.wake.set()
                        continue
                    self.update_universe(day, dt)
                    await self.a.refresh(c)
                    self.a.wake.set()
                    self.capital.trigger.set()
                self.calculate(self.a.now(), True)
                self.error = ""
            except Exception as e:
                self.error = "补采中 · " + type(e).__name__
                logging.getLogger(__name__).exception("daybook")
            finally:
                self.scanning = False
            current = self.a.now()
            period = 30 if 800 <= t < 1510 else 90
            delay = max(2, period - (time.monotonic() - started))
            if current.hour == 9 and current.minute == 29:
                delay = min(delay, max(1, 60 - current.second))
            if current.hour == 8 and current.minute < 15:
                delay = min(delay, max(1, 900 - current.minute * 60 - current.second))
            try:
                await asyncio.wait_for(self.wake.wait(), delay)
            except TimeoutError:
                pass

    def record(self, dt, d):
        a = self.a
        plan = dict(
            stamp=dt.isoformat(),
            day=d["day"],
            stage=d["phase"],
            kind=d["daytype"],
            line=d["line"],
            answers=d["answers"],
            branch=d["branch"],
            risk=d["risk"],
            chosen=d["chosen"],
            volume=d.get("amount"),
            breadth=self.data.get("breadth"),
            auction=d["auction"],
            anchor=d["anchor"],
            rules=d["levels"],
        )
        self.reports.insert(0, plan)
        del self.reports[320:]
        self.save("versions", self.reports)
        if d["phase"] == "收盘复盘" or d["phase"] == "隔夜准备":
            # Mark only sessions for which every held stock has a real closing price.
            prices = {
                k: r["px"]
                for k, r in a.saved_rows.items()
                if r["stamp"][:10] == d["prior"]
                and r["stamp"][11:16] >= "15:00"
                and not r.get("conflict")
            }
            if SH in prices:
                self.equity[d["prior"]] = prices
                self.equity = dict(sorted(self.equity.items())[-90:])
                self.save("equity", self.equity)

    def sampling(self, dt, rows):
        tm = dt.strftime("%H:%M")
        for k, r in {
            **self.data.get("world", {}),
            **self.data.get("boards", {}),
            **{
                k: v
                for k, v in rows.items()
                if k in [SH, SZ, "sh000688", "sz399006"] or pulse.code(k)
            },
        }.items():
            if r.get("conflict"):
                continue
            date = r.get("stamp", self.data.get("seen", {}).get("boards", ""))[:10]
            if not date:
                continue
            key = r.get("stamp", "")[11:16] or self.data["seen"]["boards"][11:16]
            group = self.charts.get(k, {})
            if group.get("date") != date:
                group = self.charts[k] = {"date": date, "points": {}}
            group["points"][key] = r["change"]
            if len(group["points"]) > 360:
                del group["points"][min(group["points"])]
        if len(self.charts) > 240:
            self.charts = {
                k: x
                for k, x in self.charts.items()
                if k in rows or k in pulse.WORLD or k in self.data.get("boards", {})
            }
        if tm != getattr(self, "chartminute", None):
            self.chartminute = tm
            self.save("charts", self.charts)

    def calculate(self, dt, force=False):
        a = self.a
        today = str(dt.date())
        day, prev, before = self.feed_day(dt)
        t = a.hhmm(dt)
        live = day == today
        phase = m.when(dt) if live else "收盘复盘"
        old = self.current
        changed = old.get("day") != day or old.get("phase") != phase
        rows = {} if a.snapshot.get("offline", True) else a.snapshot.get("rows", {})
        sh = rows.get(SH)
        valid = live and m.fresh(sh, dt)
        marketOpen = live and feeds.active("CN", dt)
        locked = self.lock.get("day") == day
        opening = live and t >= 925
        # Intraday cut-offs use the last completed session. A missed opening cannot be backfilled with later observations.
        line, shhist = m.relative(day, a.bars.get(SH, []))
        base = float(shhist[-1][2]) if shhist and shhist[-1][0] == prev else None
        if not base:
            line = None
        levels = self.lines.get("stocks", {}) if self.lines.get("day") == day else {}
        if self.lines.get("day") == day and self.lines.get("line"):
            line = self.lines["line"]
        tape = self.data.get("vol", {})
        if tape.get("day") not in (prev, day):
            tape = {}
        if (
            not live
            and tape.get("day") == prev
            and self.data.get("breadth", {}).get("day") == prev
        ):
            self.data.setdefault("breadthDays", {})[prev] = self.data["breadth"]
            self.data["breadthDays"] = dict(
                sorted(self.data["breadthDays"].items())[-6:]
            )
        boards, lookup = m.lineups(
            self.data, tape.get("actual"), prev, before, self.evidence.get(day, {})
        )
        if self.basis.get("day") != day:
            self.basis = {"day": day, "rows": {}}
        for k, r in rows.items():
            if (
                r.get("stamp", "")[:10] == prev
                and r["stamp"][11:16] >= "15:00"
                and not r.get("conflict")
                and pulse.code(k)
            ):
                self.basis["rows"][k] = r
        out = []
        for k in a.codes():
            if not pulse.code(k):
                continue
            r = rows.get(k) or a.saved_rows.get(k)
            if live and t < 930 and k in self.basis["rows"]:
                r = self.basis["rows"][k]
            if not r:
                out.append(
                    dict(
                        code=k,
                        name=k,
                        px=None,
                        change=None,
                        stamp="",
                        tests=[None] * 7,
                        passed=False,
                        sector="",
                        grade="—",
                        confirmed=False,
                        imported=k in levels,
                        entry=levels.get(k, {}).get("entry"),
                        stop=levels.get(k, {}).get("stop"),
                        goal=levels.get(k, {}).get("goal"),
                        intensity=None,
                        flow=None,
                        flowSource="暂无报价",
                        rr=0,
                    )
                )
                continue
            facts = self.data.get("pool", {}).get(k, {})
            if facts and abs(facts["px"] / r["px"] - 1) < 0.002:
                r = {**facts, **{h: v for h, v in r.items() if v is not None}}
            flow = self.cashflows.get(k, {})
            current_flow = a.flows.get(k)
            value = None
            flowSource = "待核"
            flowStamp = None
            if (
                (not live or t < 930)
                and flow.get("day") == prev
                and r["stamp"][:10] == prev
                and (not flow.get("price") or capital.price_ok(flow["price"], r["px"]))
            ):
                value = flow.get("amount")
                flowSource = flow.get("source", capital.EAST)
                flowStamp = prev
            if (
                current_flow
                and current_flow[0][:10] == r["stamp"][:10]
                and live
                and 930 <= t < 1500
                and (
                    capital.fresh(datetime.fromisoformat(current_flow[0]), dt)
                    and m.fresh(r, dt)
                    or capital.morning_snapshot(
                        datetime.fromisoformat(current_flow[0]), dt
                    )
                    and r["stamp"][11:16] >= "11:30"
                    and not r.get("conflict")
                )
            ):
                value = current_flow[1]
                flowStamp = current_flow[0]
                label = self.capital.labels.get(k)
                flowSource = (
                    label[1] if label and label[0] == flowStamp else capital.BULK
                )
            sector = lookup.get(k, "")
            x = m.screen(
                k,
                r,
                a.bars.get(k, []),
                r["stamp"][:10],
                levels.get(k, {}),
                sector,
                value,
            )
            if (
                not any(z[0] == prev for z in a.bars.get(k, [])[-4:])
                or r["stamp"][:10] not in {prev, day}
                or r.get("conflict")
            ):
                x["tests"][4] = None
                x["passed"] = False
            x.update(
                grade=boards.get(sector, {}).get("grade", "—"),
                flowSource=flowSource,
                flowStamp=flowStamp,
                stamp=r["stamp"],
                source=r.get("provider"),
                confirmed=k in rows
                and not r.get("conflict")
                and (not feeds.active("CN", dt) or m.fresh(r, dt)),
            )
            out.append(x)
        out.sort(
            key=lambda x: (
                x["imported"],
                x["passed"],
                sum(b is True for b in x["tests"]),
                x["intensity"] or 0,
            ),
            reverse=True,
        )
        passes = [x for x in out if x["passed"] and x["confirmed"]]
        qualified = (
            True if any(x["grade"] in ("A", "S") for x in boards.values()) else None
        )
        assessment = m.evaluate(self.data, day, prev, line, base, passes, qualified, dt)
        chosen = [x for x in passes if x["rr"] >= 3 and x["grade"] in ("A", "S")][:3]
        auction = dict(old.get("auction", {})) if old.get("day") == day else {}
        if not locked and (auction.get("09:25", {}).get("amount") or 0) <= 0:
            auction.pop("09:25", None)
        if (
            live
            and not locked
            and 915 <= t < 930
            and sh
            and not sh.get("conflict")
            and sh["stamp"][:10] == today
        ):
            slot = int(sh["stamp"][11:16].replace(":", ""))
            if (
                915 <= slot < 930
                and (slot < 925 or (sh.get("amount") or 0) > 0)
                and -2
                <= (dt - datetime.fromisoformat(sh["stamp"])).total_seconds()
                <= 60
            ):
                num = "09:15" if slot < 920 else "09:20" if slot < 925 else "09:25"
                auction[num] = dict(
                    price=sh["px"],
                    amount=sh.get("amount"),
                    time=sh["stamp"][11:19],
                    strength="强"
                    if sh["change"] > 0.3
                    else "弱"
                    if sh["change"] < -0.3
                    else "平",
                )
        if "09:25" in auction:
            self.auctions[day] = auction["09:25"]
            self.auctions = dict(sorted(self.auctions.items())[-12:])
            if self.a.get("auctions7") != self.auctions:
                self.save("auctions", self.auctions)
        volumeRatio = None
        if self.auctions.get(prev, {}).get("amount") and auction.get("09:25", {}).get(
            "amount"
        ):
            volumeRatio = round(
                auction["09:25"]["amount"] / self.auctions[prev]["amount"], 2
            )
        if opening and not locked and (t >= 930 or "09:25" in auction):
            if (
                volumeRatio is not None
                and volumeRatio < 0.7
                and assessment["daytype"] != "防守日"
            ):
                assessment["daytype"] = "观望日"
            if "09:25" not in auction or not line or t >= 930:
                if assessment["daytype"] != "防守日":
                    assessment["daytype"] = "观望日"
                chosen = []
            if line and auction.get("09:25", {}).get("price", line) < line:
                assessment["daytype"] = "防守日"
            self.lock = dict(
                day=day,
                assessment=assessment,
                line=line,
                chosen=chosen,
                missed="09:25" not in auction or t >= 930,
                broken=False,
                opening=self.exposure(rows)[0],
            )
            self.save("lock", self.lock)
            locked = True
        if locked:
            assessment = self.lock["assessment"]
            line = self.lock["line"]
            chosen = self.lock["chosen"]
            if (
                marketOpen
                and valid
                and line
                and sh["px"] < line
                and not self.lock["broken"]
            ):
                self.lock["broken"] = True
                self.save("lock", self.lock)
                changed = True
            if self.lock["broken"]:
                assessment["daytype"] = "防守日"
        branch = (
            decision(
                {int(k): v for k, v in a.snapshot.get("history", {}).items()}, line, t
            )[0]
            if line and live and t >= 930 and a.snapshot.get("stamp", "")[:10] == day
            else "待确认"
        )
        if locked and self.lock["broken"]:
            branch = "破位"
        typ = assessment["daytype"]
        cap = {
            "进攻日": 65,
            "换结构日": self.lock.get("opening", 0)
            if locked
            else self.exposure(rows)[0],
            "防守日": 35,
            "观望日": 0,
        }[typ]
        if typ in ("防守日", "观望日"):
            chosen = []
        actions, risk = self.actions(
            dt,
            rows,
            lookup,
            chosen,
            levels,
            marketOpen,
            branch,
            cap,
            typ,
            index_ok=valid,
        )
        plan = dict(
            **assessment,
            volumeRatio=volumeRatio,
            customLine=self.lines.get("line") if self.lines.get("day") == day else None,
            day=day,
            prior=prev,
            line=line,
            phase=phase,
            locked=locked,
            missed=locked and self.lock.get("missed"),
            branch=branch,
            auction=auction,
            cap=cap,
            chosen=chosen,
            items=out,
            risk=risk,
            levels=levels,
            actions=actions,
            universe=self.universe,
            scanInfo=self.scan_info,
            intradayPool=self.intraday,
            discovered=self.discovered,
            rotation=self.rotation,
            amount=tape.get("actual"),
            checked=live and t >= 815,
            stamp=dt.isoformat(),
            passed=len(passes),
            sectors=boards,
        )
        if (
            prev not in self.equity
            and not live
            and sh
            and sh["stamp"][:10] == prev
            and sh["stamp"][11:16] >= "15:00"
            and not sh.get("conflict")
        ):
            changed = True
        if (
            old.get("day") == day
            and self.a.snapshot.get("stamp")
            and dt.timestamp() - getattr(self, "chartPoll", 0) > 15
        ):
            self.sampling(dt, rows)
            self.chartPoll = dt.timestamp()
        self.current = plan
        self.fresh_session = True
        if (
            changed
            or force
            or old.get("auction") != auction
            or dt.timestamp() - self.last >= 60
        ):
            self.last = dt.timestamp()
            self.save("day", plan)
            self.save("basis", self.basis)
            self.sampling(dt, rows)
            if (
                changed
                or old.get("auction") != auction
                or not self.reports
                or self.reports[0]["chosen"] != chosen
                or self.reports[0]["line"] != line
                or self.reports[0]["answers"] != assessment["answers"]
                or self.reports[0]["rules"] != levels
            ):
                self.record(dt, plan)
        self.rev += 1
        self.notify(plan, dt)

    def exposure(self, rows):
        ac = self.a.ledger()
        pos = {
            k: p for k, p in sorted(ac["pos"].items()) if pulse.code(k) and p["qty"] > 0
        }
        value, w = m.stock_risk(pos, rows)
        total = ac["cash"]["CN"] + value
        return (
            value * 100 / total,
            total,
            pos,
            {k: v * 100 / total for k, v in w.items()},
        )

    def actions(
        self, dt, rows, lookup, chosen, levels, isopen, branch, cap, kind, index_ok=True
    ):
        a = self.a
        t = a.hhmm(dt)
        day = str(dt.date())
        fills = a.store.fills()
        exposure, nav, pos, weights = self.exposure(rows)
        groups = {}
        risk = 0
        actions = []
        details = []
        ready = True
        regular = isopen and (945 <= t < 1130 or 1300 <= t < 1450)
        candidates = {}
        stops_changed = False
        for k, p in pos.items():
            r = rows.get(k)
            cost = p["cost"]
            px = r["px"] if r else cost
            valid = m.fresh(r, dt)
            ready = ready and valid and bool(lookup.get(k))
            sector = lookup.get(k, "")
            groups[sector] = groups.get(sector, 0) + weights[k]
            buys = [x for x in fills if x["code"] == k and x["qty"] > 0]
            since = buys[-1]["stamp"] if buys else day
            held = sum(since[:10] <= z[0] < day for z in a.bars.get(k, []))
            prior = self.stops.get(k, {})
            if prior.get("since") != since:
                prior = {}
            term = levels.get(k, {})
            stop = max(term.get("stop", cost * 0.95), prior.get("stop", 0))
            if valid and isopen:
                stop = m.moving(stop, px, cost)
            goal = term.get("goal", prior.get("goal", cost * 1.15))
            self.stops[k] = dict(
                since=since, stop=stop, goal=goal, main=prior.get("main", False)
            )
            stops_changed |= prior != self.stops[k]
            risk += weights[k] * max(0, 1 - stop / px)
            details.append(
                dict(
                    code=k,
                    stop=round(stop, 2),
                    goal=round(goal, 2),
                    held=held,
                    weight=round(weights[k], 3),
                    fresh=valid,
                )
            )
            if not regular or not valid:
                continue
            flow = self.liveflow(k, dt)
            lost = bool(
                sector
                and self.data.get("ranks", {}).get(sector, {}).get("rank", 0) > 5
                and self.data.get("sectorTime", "")[:10] == day
                and self.data["sectorTime"][11:16] >= "09:30"
                and 0
                <= (
                    dt - datetime.fromisoformat(self.data["sectorTime"])
                ).total_seconds()
                < 210
                and prior.get("main")
            )
            why = m.sell_reason(
                r,
                stop,
                goal,
                flow,
                held,
                cost,
                lost,
                index_ok and branch == "破位" and exposure > 35,
            )
            candidates[k] = dict(
                code=k,
                name=r["name"],
                why=why,
                side="sell",
                px=px,
                stop=round(stop, 2),
                goal=round(goal, 2),
            )

        # First account for independent exits. Allocate the remaining budget
        # shortfall once, largest overweight first, with stable code ties.
        projected = groups.copy()
        remaining_risk, remaining_weight = risk, exposure

        def priority(k):
            sector = lookup.get(k)
            return (
                not candidates[k]["why"],
                weights[k] <= 12,
                not sector or groups[sector] <= 25,
                -weights[k],
                k,
            )

        for k in sorted(candidates, key=priority):
            x = candidates[k]
            p = pos[k]
            available = p["qty"] - p["today"]
            sector = lookup.get(k, "")
            loss = max(0, 1 - self.stops[k]["stop"] / x["px"])
            if x["why"]:
                qty = available
                if "冲高" in x["why"]:
                    # A half exit is one intent, not half the remaining position
                    # again on every fresh quote. Hard stops still take priority.
                    clips = [
                        f
                        for f in fills
                        if f["code"] == k
                        and f["stamp"][:10] == day
                        and f.get("rule") == "manual7-" + x["why"]
                        and f["qty"] < 0
                    ]
                    if clips:
                        left = abs(clips[0]["requested"]) - sum(
                            abs(f["qty"]) for f in clips
                        )
                        if left <= 0:
                            continue
                        qty = min(available, left)
                    else:
                        qty = min(available, math.ceil(p["qty"] / 200) * 100)
            elif t >= 1015:
                gap = max(
                    weights[k] - 12,
                    projected[sector] - 25 if sector else 0,
                    (remaining_risk - 2) / loss if loss and ready else 0,
                    remaining_weight - 35 if index_ok and kind == "防守日" else 0,
                )
                if gap <= 1e-9:
                    continue
                qty = min(
                    available,
                    math.ceil(gap * p["qty"] / weights[k] / 100 - 1e-10) * 100,
                )
                x["why"] = "减仓 · 超出预算"
            else:
                continue
            cut = weights[k] * qty / p["qty"]
            projected[sector] -= cut
            remaining_weight -= cut
            remaining_risk -= cut * loss
            actions.append(dict(x, qty=qty))
        if stops_changed:
            self.save("stop", self.stops)
        if regular:
            for k, term in levels.items():
                if k in pos or not m.fresh(rows.get(k), dt):
                    continue
                r = rows[k]
                if r["px"] <= term["stop"] or r["px"] >= term["goal"]:
                    actions.append(
                        dict(
                            code=k,
                            name=r["name"],
                            why="止损线触及"
                            if r["px"] <= term["stop"]
                            else "目标线触及",
                            side="watch",
                            qty=0,
                            px=r["px"],
                            stop=term["stop"],
                            goal=term["goal"],
                        )
                    )
        summary = dict(
            exposure=round(exposure, 2),
            used=round(risk, 3),
            nav=round(nav, 2),
            positions=details,
            ready=ready,
            indexOK=index_ok,
        )
        actions.sort(key=lambda z: 0 if "止损" in z["why"] else 1)
        if (
            any(x["side"] == "sell" for x in actions)
            or not regular
            or not index_ok
            or not ready
            or branch != "守住"
            or kind not in ("进攻日", "换结构日")
            or not (1045 <= t < 1130 or 1300 <= t < 1430)
        ):
            return actions, summary
        bought = {
            f["code"]
            for f in fills
            if f["stamp"][:10] == day and f["qty"] > 0 and pulse.code(f["code"])
        }
        for x in chosen:
            k = x["code"]
            r = rows.get(k)
            s = x["sector"]
            if (
                not m.fresh(r, dt)
                or not s
                or lookup.get(k) != s
                or k not in pos
                and len(bought) >= 3
            ):
                continue
            p = r["px"]
            if k in pos and (p <= pos[k]["cost"] or t < 1300):
                continue
            if k in bought and k not in pos:
                continue
            h = [z for z in a.bars.get(k, []) if z[0] < day]
            if len(h) < 20:
                continue
            flow = self.liveflow(k, dt)
            if flow is None or flow <= 0:
                continue
            if x.get("rsi", 100) >= 70 or r.get("turn") is None or r["turn"] >= 20:
                continue
            why = m.trigger(r, x, h, flow, t)
            if not why:
                continue
            stop = round(
                max(
                    x["stop"],
                    {
                        "A": x["ma"] * 0.99,
                        "B": max(float(z[3]) for z in h[-61:-1]) * 0.98,
                        "C": float(h[-1][4]),
                        "D": p * 0.95,
                    }[why[0]],
                ),
                2,
            )
            if not 0 < stop < p or (x["goal"] - p) / (p - stop) < 3:
                continue
            room = m.sizing(
                p,
                stop,
                x["grade"],
                exposure,
                groups.get(s, 0),
                risk,
                cap,
                weights.get(k, 0),
            )
            lots = int(nav * room / 100 / (p * 100) / (2 if k not in pos else 1))
            if lots < 1:
                continue
            actions.append(
                dict(
                    code=k,
                    name=r["name"],
                    why=why,
                    side="buy",
                    qty=lots * 100,
                    px=p,
                    stop=stop,
                    goal=x["goal"],
                )
            )
            reserved = lots * p * 10000 / nav
            groups[s] = groups.get(s, 0) + reserved
            exposure += reserved
            risk += reserved * (1 - stop / p)
            bought.add(k)
        return actions, summary

    def liveflow(self, k, dt):
        item = self.a.flows.get(k)
        if item and capital.fresh(datetime.fromisoformat(item[0]), dt):
            return item[1]

    def notify(self, plan, dt):
        a = self.a
        day = plan["day"]
        pending = {}
        for x in plan["actions"]:
            ident = day + x["code"] + x["why"]
            v = self.alerts.get(ident) or dict(start=dt.isoformat(), last=0, ack=False)
            pending[ident] = v
            x["id"] = ident
            x["ack"] = v["ack"]
            if not v["ack"] and dt.timestamp() - v["last"] >= 300:
                a.log(
                    day,
                    ident + str(int(dt.timestamp())),
                    x["name"]
                    + " · "
                    + x["why"]
                    + " · "
                    + str(x["px"])
                    + (
                        " · 自定观察"
                        if x["side"] == "watch"
                        else " · T+1 暂不可卖"
                        if not x["qty"]
                        else ""
                    ),
                    dt,
                )
                v["last"] = dt.timestamp()
            if self.automation == day and x["qty"] and self.error:
                x["blocked"] = "采集异常 · 条件模拟已暂停"
            if self.automation == day and x["qty"] and not self.error:
                nonce = (
                    "manual7-"
                    + day
                    + x["code"]
                    + x["side"]
                    + ("pm" if a.hhmm(dt) >= 1300 else "am")
                )
                if x["side"] == "sell":
                    # One clip per distinct, strictly newer eligible quote.
                    stamp = a.snapshot["rows"][x["code"]]["stamp"]
                    previous = a.db.execute(
                        "select source from fills where code=? and qty<0 order by id desc limit 1",
                        (x["code"],),
                    ).fetchone()
                    if previous and datetime.fromisoformat(
                        previous[0]
                    ) >= datetime.fromisoformat(stamp):
                        x["blocked"] = f"剩余 {x['qty']} 股待下一笔有效报价复核"
                        continue
                    nonce += "-" + stamp
                elif a.db.execute(
                    "select 1 from fills where nonce=?", (nonce,)
                ).fetchone():
                    x["blocked"] = "本时段已有模拟买入，未重复执行"
                    continue
                try:
                    result = a.store.trade(
                        nonce,
                        x["code"],
                        x["qty"] * (1 if x["side"] == "buy" else -1),
                        a.snapshot["rows"][x["code"]],
                        dt,
                        "manual7-" + x["why"],
                        day,
                        "手册条件模拟",
                    )
                    if result:
                        done = abs(result["qty"])
                        left = x["qty"] - done
                        x.update(filled=done, remaining=left)
                        if left:
                            reason = (
                                "待新报价复核"
                                if x["side"] == "sell"
                                else "本时段不重复买入"
                            )
                            x["blocked"] = (
                                f"已模拟成交 {done} 股，剩余 {left} 股 · {reason}"
                            )
                    if result and x["side"] == "buy":
                        self.stops[x["code"]] = dict(
                            since=result["stamp"],
                            stop=x["stop"],
                            goal=x["goal"],
                            main=True,
                        )
                        self.save("stop", self.stops)
                except ValueError as err:
                    x["blocked"] = str(err)
        if pending or self.alerts:
            self.save("events", pending)
        self.alerts = pending

    def view(self, dt):
        p = self.current
        if not p:
            return None

        # Never return a persisted notification as an active trade.
        safe = (
            self.fresh_session
            and not self.a.snapshot.get("offline")
            and abs((dt - datetime.fromisoformat(p["stamp"])).total_seconds()) <= 30
            and feeds.active("CN", dt)
        )
        ctx = self.data.get("breadth", {})
        tape = self.data.get("vol", {})
        base = self.data.get("breadthDays", {}).get(
            p["prior"] if ctx.get("day") == p["day"] else pulse.dates(dt)[2]
        )
        regime = None
        if base and ctx and tape.get("ratio") and tape.get("day") == ctx.get("day"):
            better = ctx["rise"] - ctx["fall"] > base["rise"] - base["fall"]
            regime = (
                ("扩散反弹" if better else "量增抱团")
                if tape["ratio"] > 1
                else ("缩量惜售" if better else "缩量走弱")
            )
        return dict(
            p,
            regime=regime,
            actions=[x for x in p["actions"] if not self.error or x["side"] != "buy"]
            if safe
            else [],
            active=safe,
            feeds=self.collector.health,
            capitalError=self.capital.error,
            capitalGaps={
                x["code"]: {
                    "stamp": self.a.flows.get(x["code"], [None])[0],
                    "source": self.capital.labels.get(x["code"], [None, None])[1],
                }
                for x in p["items"]
                if x.get("flow") is None
            },
            charts=self.charts,
            world=self.data.get("world", {}),
            volume=self.data.get("vol", {}),
            breadth=self.data.get("breadth", {}),
            discovery=self.discovery(dt, p),
            ranked=len(self.data.get("pool", {})),
            sourceTime=self.data.get("sectorTime"),
            auto=self.automation == p["day"],
            versions=self.reports[:12],
            journal=self.journal.get(p["prior"], {}),
            issue=self.error if self.fresh_session else "等待首轮校对",
            steps=m.STEPS,
            filters=m.FILTERS,
        )

    def edit(self, item, dt):
        a = self.a
        day, prev, _ = self.feed_day(dt)
        if not isinstance(item, dict) or item.get("day") != day:
            raise ValueError("计划日已切换，请刷新")
        kind = item.get("kind")
        if kind in ("levels", "proof"):
            if day == str(dt.date()) and a.hhmm(dt) >= 925:
                raise ValueError("09:25 已定档，收盘生成次日计划后再修改")
            if kind == "levels":
                stocks = m.levels(item.get("stocks"))
                line = float(item["line"]) if item.get("line") else None
                if line is not None and not 0 < line < 100000:
                    raise ValueError("请输入有效指数线")
                self.lines = dict(day=day, line=line, stocks=stocks)
                self.save("levels", self.lines)
                a.wake.set()
            else:
                k = item.get("sector")
                if k not in self.data.get("boards", {}):
                    raise ValueError("请选择行业")
                if item.get("clear"):
                    self.evidence.setdefault(day, {}).pop(k, None)
                else:
                    n, r, z = [int(item[key]) for key in ["sessions", "rank", "limit"]]
                    text = item["source"].strip()
                    if not (
                        1 <= n <= 100
                        and 1 <= r <= 200
                        and 0 <= z <= 500
                        and 6 <= len(text) <= 180
                        and item.get("verified") is True
                    ):
                        raise ValueError("请核对来源和主力资金证据")
                    self.evidence.setdefault(day, {})[k] = dict(
                        day=prev,
                        verified=True,
                        sessions=n,
                        rank=r,
                        limit=z,
                        source=text,
                    )
                self.save("evidence", self.evidence)
            self.automation = None
            self.save("simulate", None)
            self.wake.set()
        elif kind == "ack":
            if item.get("id") in self.alerts:
                self.alerts[item["id"]]["ack"] = True
                self.save("events", self.alerts)
        elif kind == "log":
            note = {
                k: str(item.get(k, ""))[:280]
                for k in ("claim", "invalid", "next", "source", "grade")
            }
            self.journal[prev] = note
            self.save("journal", self.journal)
        elif kind == "retry":
            self.capital.trigger.set()
            self.wake.set()
        else:
            raise ValueError("不支持的操作")
        self.calculate(dt, True)

    def wave(self):
        """Valuate only handbook fills and compare with leaving initial cash untouched."""
        fills = [
            x for x in self.a.store.fills() if x.get("rule", "").startswith("manual7-")
        ]
        cash = 1000000.0
        hold = {}
        points = []
        applied = 0
        peak = cash
        marks = dict(self.equity)
        dt = self.a.now()
        if feeds.active("CN", dt) and not self.a.snapshot.get("offline"):
            marks[str(dt.date())] = {
                k: x["px"] for k, x in self.a.snapshot["rows"].items() if m.fresh(x, dt)
            }
        # Apply fills even on days without a usable valuation, including before
        # the oldest retained close. Never fabricate a missing mark.
        by_day = {}
        for f in fills:
            by_day.setdefault(f["stamp"][:10], []).append(f)
        for day in sorted(set(marks) | set(by_day)):
            for f in by_day.get(day, []):
                k = f["code"]
                n = f["qty"]
                if hold.get(k, 0) + n < 0:
                    continue
                hold[k] = hold.get(k, 0) + n
                cash -= n * f["px"] + f["fee"]
                applied += 1
            prices = marks.get(day)
            if not prices or any(n and k not in prices for k, n in hold.items()):
                continue
            val = cash + sum(n * prices[k] for k, n in hold.items() if n)
            peak = max(peak, val)
            points.append(
                dict(
                    day=day,
                    nav=round(val, 2),
                    net=round((val / 1e6 - 1) * 100, 4),
                    draw=round((val / peak - 1) * 100, 4),
                    index=prices.get(SH),
                )
            )
        return dict(points=points, fills=applied, excluded=len(fills) - applied)
