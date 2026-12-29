"""Headless Guanchao primary. The local editing and order APIs are never served."""

import argparse
import asyncio
import base64
import hashlib
import ipaddress
import json
import logging
import os
import re
import secrets
import ssl
import subprocess
import sys
import time
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from starlette.middleware.gzip import GZipMiddleware

from nas_link import FIELDS, NET, PORT, atomic

HOME = Path(__file__).resolve().parent
PRIVATE = HOME / "local" / "primary"
AGENT = "local.guanchao.primary"


def provision(host, folder=PRIVATE):
    if ipaddress.ip_address(host) not in NET:
        raise ValueError("Use the NAS Tailscale IPv4 address")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any(folder.iterdir()):
        raise FileExistsError("Separate provisioning prevents accidental rekeying")
    subprocess.run(
        [
            "/usr/bin/openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "730",
            "-sha256",
            "-subj",
            "/CN=Guanchao",
            "-addext",
            f"subjectAltName=IP:{host}",
            "-addext",
            "extendedKeyUsage=serverAuth",
            "-addext",
            "basicConstraints=critical,CA:FALSE",
            "-keyout",
            str(folder / "key.pem"),
            "-out",
            str(folder / "server.pem"),
        ],
        check=True,
    )
    atomic(folder / "address", host)


def issue(name, folder=PRIVATE):
    if not re.fullmatch("[a-z0-9_-]{1,32}", name):
        raise ValueError("device name")
    address = (folder / "address").read_text().strip()
    der = ssl.PEM_cert_to_DER_cert((folder / "server.pem").read_text())
    key = secrets.token_hex(32)
    # Only digests of device tokens persist on the server.
    atomic(folder / "devices" / name, hashlib.sha256(key.encode()).hexdigest())
    return f"GC9:{address}:{key}:" + base64.b64encode(der).decode()


def allowed(header, folder):
    if not re.fullmatch("Bearer [0-9a-f]{64}", header):
        return None
    digest = hashlib.sha256(header[7:].encode()).hexdigest()
    for path in (folder / "devices").glob("*"):
        if path.is_file() and re.fullmatch("[a-z0-9_-]{1,32}", path.name):
            if secrets.compare_digest(path.read_text().strip(), digest):
                return path.name
    return None


async def snapshot(engine, after, rev, brief=False):
    # This is a dedicated paper engine. Do not export settings, balances,
    # personal journals, reports, raw database rows or model credentials.
    if brief and re.fullmatch("[0-9a-f]{32}", rev):
        dt = engine.now()
        opened = {m: engine.active(m, dt) for m in ("CN", "HK", "US")}
        stamp = engine.snapshot.get("stamp")
        old = (
            not stamp
            or bool(engine.snapshot.get("offline"))
            or not -2
            <= (dt - datetime.fromisoformat(stamp)).total_seconds()
            <= (12 if any(opened.values()) else 180)
        )
        digest = rev
        summary = {"opened": opened, "old": old}
    else:
        summary = None
        raw = await engine.state()
        view = {k: raw[k] for k in FIELDS}
        if view["handbook"]:
            view["handbook"] = dict(
                view["handbook"], journal={}, versions=[], auto=False
            )
        blob = json.dumps(
            view, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode()
        digest = hashlib.sha256(blob).hexdigest()[:32]
    sql = """ from alerts where (k like 'scan82-%' or k like 'v1-%'
        or k like 'monitor-gap-%' or substr(k,1,10)=day)"""
    latest = engine.db.execute("select coalesce(max(id),0)" + sql).fetchone()[0]
    events = engine.db.execute(
        "select id,day,k,stamp,msg" + sql + " and id>? order by id limit 100", (after,)
    ).fetchall()
    result = dict(
        schema=1,
        build=engine.CONFIG["version"],
        at=engine.now().isoformat(),
        rev=digest,
        latest=latest,
        events=events,
    )
    if summary:
        result["brief"] = summary
    elif rev != digest:
        result["view"] = view
    return result


def endpoint(engine, folder=PRIVATE):
    api = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    api.add_middleware(GZipMiddleware, minimum_size=1024)
    recent = {}

    @api.get("/v1/snapshot")
    async def read(
        request: Request,
        after: int = Query(0, ge=0, le=2**63 - 1),
        rev: str = Query("", max_length=32),
        brief: bool = False,
    ):
        name = allowed(request.headers.get("authorization", ""), folder)
        if not name:
            raise HTTPException(401, "unauthorized")
        if request.headers.get("origin"):
            raise HTTPException(403, "client only")
        t = time.monotonic()
        if t - recent.get(name, -1) < 0.15:
            raise HTTPException(429, "retry later")
        recent[name] = t
        content = await snapshot(engine, after, rev, brief)
        if t - recent.get((name, "receipt"), -60) > 30:
            receipt = dict(
                at=content["at"],
                cursor=after,
                latest=content["latest"],
                revision=rev,
                brief=brief,
            )
            atomic(folder / "receipts" / (name + ".json"), json.dumps(receipt))
            recent[name, "receipt"] = t
        return JSONResponse(
            content,
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    return api


async def serve():
    import fcntl

    import nas_audit

    if Path.cwd() != HOME:
        raise RuntimeError("Run in the NAS installation directory")
    address = (PRIVATE / "address").read_text().strip()
    if ipaddress.ip_address(address) not in NET:
        raise RuntimeError("Private network address required")
    lock = (PRIVATE / "running.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.environ.update(GUANCHAO_HOME=str(HOME), DESK_DB=str(HOME / "local/desk.db"))
    if (HOME / "local/nas.pair").exists():
        raise RuntimeError("A primary cannot be paired as a client")
    import app

    app.is_primary = True
    app.desk.automation = None
    api = endpoint(app)
    server = uvicorn.Server(
        uvicorn.Config(
            api,
            host=address,
            port=PORT,
            proxy_headers=False,
            access_log=False,
            server_header=False,
            log_config=None,
            limit_concurrency=16,
            timeout_keep_alive=6,
            timeout_graceful_shutdown=4,
            lifespan="off",
            ssl_certfile=str(PRIVATE / "server.pem"),
            ssl_keyfile=str(PRIVATE / "key.pem"),
        )
    )
    audit = HOME / "local/nas-audit"
    digest = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in HOME.glob("*.py")
    }

    async def heartbeat():
        while True:
            dt = app.now()
            tick = await app.tick()
            record = dict(
                at=dt.isoformat(),
                pid=os.getpid(),
                started=started,
                build=tick["build"],
                engine=tick["stamp"],
                offline=tick["old"],
                last=tick["last"],
                listening=server.started,
                files=digest,
            )
            atomic(PRIVATE / "running.json", json.dumps(record))
            await asyncio.sleep(10)

    # Keep capturing even while the private interface is unavailable, e.g.
    # before Tailscale reconnects after login. Never fall back to 0.0.0.0.
    async def network():
        import socket

        while True:
            sock = socket.socket()
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind((address, PORT))
                sock.listen(16)
                sock.setblocking(False)
            except OSError as exc:
                sock.close()
                logging.getLogger(__name__).warning(
                    "Private listener unavailable: %s", exc.errno
                )
                await asyncio.sleep(20)
                continue
            try:
                await server.serve(sockets=[sock])
                return
            finally:
                sock.close()

    started = app.now().isoformat()
    async with app.lifespan(app.app):
        jobs = [asyncio.create_task(f()) for f in (heartbeat, network)]
        jobs.append(asyncio.create_task(nas_audit.watch(app, audit)))
        try:
            done, _ = await asyncio.wait(
                [*jobs, app.mirror.client_task], return_when=asyncio.FIRST_COMPLETED
            )
            for task in done:
                task.result()
        finally:
            for task in jobs:
                task.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
    lock.close()


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    cmd = parser.add_mutually_exclusive_group(required=True)
    cmd.add_argument("--init", metavar="TAILSCALE_IP")
    cmd.add_argument("--issue", metavar="DEVICE")
    cmd.add_argument("--serve", action="store_true")
    opts = parser.parse_args()
    if opts.init:
        provision(opts.init)
    elif opts.issue:
        if sys.stdout.isatty():
            raise SystemExit("Redirect to a private pairing file")
        print(issue(opts.issue))
    else:
        logging.basicConfig(
            level=logging.WARNING,
            format="%(asctime)s %(levelname)s %(message)s",
            handlers=[
                RotatingFileHandler(
                    PRIVATE / "engine.log", maxBytes=2_000_000, backupCount=3
                )
            ],
        )
        asyncio.run(serve())
