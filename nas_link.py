"""Read-only NAS mirror. No credentials in the public build or web state."""

import asyncio
import base64
import hashlib
import ipaddress
import json
import os
import re
import sqlite3
import ssl
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx

PORT = 18941
NET = ipaddress.ip_network("100.64.0.0/10")
# Only these fields may replace client state. In particular, account, rules,
# local history, delivery cursor, custom reports and credentials stay local.
FIELDS = (
    "universe",
    "v1",
    "handbook",
    "stamp",
    "opened",
    "old",
    "planRev",
    "sources",
    "coverage",
    "rows",
)
MAX_BODY = 6 * 1024 * 1024


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".new")
    try:
        tmp.unlink(missing_ok=True)
        with os.fdopen(
            os.open(tmp, os.O_EXCL | os.O_WRONLY | os.O_CREAT, 0o600), "w"
        ) as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def connection(code):
    code = code.strip()
    if not code.startswith("GC9:") or len(code) > 4096:
        raise ValueError("pairing")
    address, secret, pem = code[4:].split(":")
    host = ipaddress.ip_address(address)
    if host not in NET or not re.fullmatch(r"[0-9a-f]{64}", secret):
        raise ValueError("invalid host or key")
    der = base64.b64decode(pem, validate=True)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_verify_locations(cadata=der)
    # Use only the paired self-signed certificate. Validate its IP SAN too.
    client = httpx.AsyncClient(
        base_url=f"https://{host}:{PORT}",
        verify=ctx,
        trust_env=False,
        headers={"Authorization": "Bearer " + secret},
        timeout=5.0,
        follow_redirects=False,
        limits=httpx.Limits(max_connections=1),
    )
    return hashlib.sha256(der).hexdigest()[:24], client


async def receive(client, after, rev, brief=False):
    async with asyncio.timeout(8):
        async with client.stream(
            "GET",
            "/v1/snapshot",
            params={"after": after, "rev": rev, "brief": int(brief)},
        ) as r:
            r.raise_for_status()
            raw = bytearray()
            async for data in r.aiter_bytes():
                if len(raw) + len(data) > MAX_BODY:
                    raise ValueError("snapshot too large")
                raw.extend(data)
    return json.loads(raw)


def validate(packet, after, rev, now):
    if packet["schema"] != 1 or not re.fullmatch("[0-9a-f]{32}", packet["rev"]):
        raise ValueError("schema")
    if abs((now - datetime.fromisoformat(packet["at"])).total_seconds()) > 30:
        raise ValueError("clock")
    if packet["rev"] != rev:
        view = packet["view"]
        if (
            set(view) != set(FIELDS)
            or not isinstance(view["universe"]["markets"], dict)
            or not isinstance(view["v1"]["book"], dict)
        ):
            raise ValueError("invalid view")
    if (
        type(packet["latest"]) is not int
        or packet["latest"] < after
        or len(packet["events"]) > 100
    ):
        raise ValueError("watermark")
    events = []
    for ident, day, k, stamp, msg in packet["events"]:
        if (
            type(ident) is not int
            or not after < ident <= packet["latest"]
            or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day)
            or not re.fullmatch(r"\d\d-\d\d \d\d:\d\d:\d\d", stamp)
            or not isinstance(msg, str)
            or len(msg) > 4096
            or not isinstance(k, str)
            or len(k) > 512
        ):
            raise ValueError("event")
        events.append((ident, day, k, stamp, msg))
        after = ident
    if not events and after != packet["latest"]:
        raise ValueError("gap")
    return events


class Mirror:
    def __init__(self, engine, directory):
        self.a = engine
        self.file = Path(directory) / "nas.pair"
        self.epoch = 0
        self.reset(self.file.is_file() and os.environ.get("DESK_DB") != ":memory:")
        self.change = asyncio.Lock()
        self.background = False
        self.kick = asyncio.Event()
        self.client_task = None

    def set_background(self, hidden):
        self.background = hidden
        if not hidden:
            self.kick.set()

    def info(self):
        if not self.paired:
            return {"mode": "local"}
        age = time.time() - self.captured
        ok = bool(self.view) and not self.error and 0 <= age <= 15
        return {
            "mode": "nas",
            "connected": ok,
            "last": self.last,
            "error": self.error or ("" if ok else "等待主端实时快照"),
            "revision": self.epoch,
            "stale": not ok
            or (self.brief["old"] if self.brief else self.view.get("old", True)),
        }

    def alert_now(self):
        if self.paired and self.last and self.captured:
            return datetime.fromisoformat(self.last) + timedelta(
                seconds=max(0, time.time() - self.captured)
            )
        return self.a.now()

    def overlay(self, state):
        status = self.info()
        state["nas"] = status
        if self.paired:
            state["alertNow"] = self.alert_now().isoformat()
            if self.view:
                state.update(self.view)
            else:
                state.update(
                    universe={"markets": {}, "progress": {}, "errors": {}},
                    v1=None,
                    handbook=None,
                    stamp=None,
                )
            if self.brief:
                status["stale"] = True
                status["error"] = "正在恢复完整计划"
                if not self.background:
                    self.kick.set()
            if status["stale"]:
                state.update(old=True, rows={}, enabled=False)
                if state.get("handbook"):
                    state["handbook"] = dict(
                        state["handbook"], active=False, actions=[]
                    )
        return state

    def ingest(self, source, packet, after, events):
        # The received high-water mark and local notification outbox commit together.
        # NAS keys are scoped by server identity so they cannot consume a local slot.
        rows = []
        for ident, day, k, stamp, msg in events:
            if k.startswith("scan82-"):
                key = "scan82-nas." + source + "." + k[7:]
            else:
                key = f"nas-{source}-{ident}"
            rows.append((day, key, stamp, msg + " · NAS"))
        if rows:
            with self.a.db as db:
                db.executemany(
                    "insert or ignore into alerts(day,k,stamp,msg) values(?,?,?,?)",
                    rows,
                )
                after = events[-1][0]
                db.execute(
                    "insert or replace into settings(k,v) values(?,?)",
                    ("nas.cursor." + source, str(after)),
                )
        self.brief = packet.get("brief")
        if not self.brief:
            self.full_time = time.time()
        if packet["rev"] != self.version:
            self.view = packet["view"]
            self.version = packet["rev"]
        self.error = ""
        self.last = packet["at"]
        self.captured = time.time()
        self.epoch += 1
        return after

    async def pull(self, source, client):
        after = self.a.get("nas.cursor." + source, 0)
        if self.background and self.version and 0 <= time.time() - self.full_time < 120:
            packet = await receive(client, after, self.version, brief=True)
        else:
            packet = await receive(client, after, self.version)
        events = validate(packet, after, self.version, self.a.now())
        return self.ingest(source, packet, after, events) < packet["latest"]

    async def follow(self):
        wait = 1
        if self.captured:
            await asyncio.sleep(0.2)
        while True:
            try:
                source, client = connection(self.file.read_text())
                async with client:
                    while True:
                        self.kick.clear()
                        more = await self.pull(source, client)
                        wait = 1
                        if more:
                            await asyncio.sleep(0.2)
                            continue
                        delay = (
                            2
                            if any((self.brief or self.view)["opened"].values())
                            else 8
                        )
                        await self.pause(delay)
            except (
                OSError,
                sqlite3.Error,
                httpx.HTTPError,
                TimeoutError,
                TypeError,
                ValueError,
                KeyError,
                IndexError,
            ) as exc:
                self.error = (
                    "账本繁忙，正在重试"
                    if isinstance(exc, sqlite3.Error)
                    else "主端不可用，请检查私网和配对码 · " + type(exc).__name__
                )
                self.epoch += 1
                self.kick.clear()
                await self.pause(wait)
                wait = min(12, wait * 2)

    async def pause(self, delay):
        try:
            await asyncio.wait_for(self.kick.wait(), delay)
        except TimeoutError:
            pass

    async def switch(self, code):
        async with self.change:
            if code is None:
                self.file.unlink(missing_ok=True)
            else:
                # Fail before touching the last working configuration.
                source, client = connection(code)
                async with client:
                    after = self.a.get("nas.cursor." + source, 0)
                    packet = await receive(client, after, "")
                    events = validate(packet, after, "", self.a.now())
                atomic(self.file, code.strip())
            running = self.client_task is not None
            await self.stop()
            self.reset(code is not None)
            try:
                if code is not None and self.a.get("nas.cursor." + source, 0) == after:
                    self.ingest(source, packet, after, events)
            except sqlite3.Error:
                self.error = "账本繁忙，正在重试"
            finally:
                if running:
                    self.start()

    def reset(self, enabled):
        self.paired = enabled
        self.view = {}
        self.version = ""
        self.brief = None
        self.full_time = 0
        self.last = None
        self.captured = 0
        self.error = ""
        self.epoch += 1

    def start(self):
        if self.client_task is not None and not self.client_task.done():
            return
        self.client_task = asyncio.create_task(
            self.follow() if self.paired else self.a.run_local()
        )

    async def stop(self):
        if self.client_task:
            self.client_task.cancel()
            await asyncio.gather(self.client_task, return_exceptions=True)
            self.client_task = None
        self.captured = 0
