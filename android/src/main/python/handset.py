"""Run the same ASGI application in process. Never bind a device port."""

import asyncio
import json
import os
import re
import threading
import traceback

ready = threading.Event()
available = threading.Event()
foreground = True
failure = None


def start(files, legacy, callback):
    global loop, failure
    try:
        os.chdir(str(files))
        os.environ["DESK_DB"] = "local/desk.db"
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop.run_until_complete(run(legacy, callback))
    except Exception as e:  # noqa: BLE001 -- startup error crosses the Java boundary
        failure = type(e).__name__
        traceback.print_exc()
        ready.set()


def visible(value):
    global foreground
    foreground = value


async def deliver(app, callback, state):
    """Advance the durable cursor only after Android accepts the post."""
    latest = (await app.tick())["last"]
    if latest <= state["last"]:
        return
    rows = await app.alert_page(state["last"], latest)
    if not rows:
        return
    from datetime import datetime

    now = app.now()
    try:
        stamp = datetime.fromisoformat(
            str(now.year) + "-" + rows[0][1].replace(" ", "T")
        ).replace(tzinfo=now.tzinfo)
        delayed = state["pending"] or not 0 <= (now - stamp).total_seconds() <= 30
    except ValueError:
        delayed = True
    if delayed or len(rows) > 8:
        count = app.db.execute(
            "select count(*) from alerts where id>? and id<=?", (state["last"], latest)
        ).fetchone()[0]
        rows = [
            (latest, "", f"已恢复同步 · {count} 条历史信号，请打开信号记录核对最新状态")
        ]
    else:
        # Only present the final phase of each plan within one poll.
        latest_by_key = {
            k.rsplit("-", 1)[0]: i for i, _, _, k in rows if k.startswith("scan82-")
        }
        rows = [
            (i, t, msg)
            for i, t, msg, k in rows
            if not k.startswith("scan82-") or latest_by_key[k.rsplit("-", 1)[0]] == i
        ]
    for ident, _, msg in rows:
        try:
            accepted = callback.push(int(ident), str(msg))
        except Exception:  # noqa: BLE001 -- a Java posting failure must not stop the engine
            accepted = False
        if not accepted:
            pending = app.db.execute(
                "select count(*) from alerts where id>?", (state["last"],)
            ).fetchone()[0]
            if pending != state["pending"]:
                state["pending"] = pending
                app.put("alertDelivery", state)
            break
        state.update(last=ident, pending=0)
        app.put("alertDelivery", state)


async def run(legacy, callback):
    global client
    import httpx

    import app

    if not app.get("mobile-v5"):
        prior = json.loads(legacy)
        valid = [
            k
            for k in prior.get("codes", "").split(",")
            if re.fullmatch(r"(?:(?:sh|sz)\d{6}|hk\d{5}|us[A-Z]{1,6})", k)
        ]
        app.put(
            "extra",
            list(
                dict.fromkeys(
                    k for k in valid if k not in app.DEFAULT and k != "sh000300"
                )
            )[:40],
        )
        rules = app.get("rules", {})
        for code in set(valid) | set(app.DEFAULT):
            raw = prior.get("rule" + code, "")
            if raw and raw[0] in "><":
                try:
                    v = float(raw[1:])
                    rules[code] = app.Rule(
                        lo=v, hi=v, kind="above" if raw[0] == ">" else "below"
                    ).model_dump()
                except ValueError:
                    continue
        app.put("rules", rules)
        app.put("mobile-v5", True)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app.app), base_url="http://localhost"
    ) as http:
        client = http
        delivery = app.get("alertDelivery")
        if delivery is None:
            delivery = {"last": (await app.tick())["last"], "pending": 0}
            app.put("alertDelivery", delivery)
        ready.set()
        while True:
            if foreground:
                async with app.lifespan(app.app):
                    available.set()
                    while foreground:
                        await deliver(app, callback, delivery)
                        await asyncio.sleep(0.85)
                    available.clear()
            await asyncio.sleep(0.25)


def request(method, path, body):
    if not ready.wait(40) or failure or not available.wait(5):
        return json.dumps([503, {"detail": "设备引擎启动中 " + (failure or "")}])
    try:
        r = asyncio.run_coroutine_threadsafe(
            client.request(
                method,
                path,
                content=body.encode(),
                headers={"X-Desk": "local", "Content-Type": "application/json"},
            ),
            loop,
        ).result(95)
        return "[" + str(r.status_code) + "," + r.text + "]"
    except Exception:  # noqa: BLE001 -- bridge returns a sanitized error
        traceback.print_exc()
        return '[500,{"detail":"设备处理失败，请核对记录后再试"}]'


def transport():
    import httpx
    from java import jclass

    feed = jclass("local.guanchao.Feed")

    class Native(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            try:
                timeout = int(1000 * request.extensions["timeout"]["read"])
                reply = await asyncio.to_thread(
                    feed.read,
                    str(request.url),
                    request.headers.get("referer", ""),
                    timeout,
                )
            except Exception as exc:
                raise httpx.ConnectError("网络请求失败", request=request) from exc
            return httpx.Response(int(reply.status), content=bytes(reply.body))

    return Native()


def reconnected():
    # Called by the Android network callback, outside the engine thread.
    import app

    if ready.is_set() and not failure and available.is_set():
        loop.call_soon_threadsafe(app.reconnect.set)
