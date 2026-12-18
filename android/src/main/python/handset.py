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
        last = (await app.tick())["last"]
        ready.set()
        while True:
            if foreground:
                async with app.lifespan(app.app):
                    available.set()
                    while foreground:
                        for record in reversed(app.logrows()):
                            if record[0] > last:
                                last = record[0]
                                callback.push(int(last), str(record[2]))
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
                buf = await asyncio.to_thread(
                    feed.read,
                    str(request.url),
                    request.headers.get("referer", ""),
                    timeout,
                )
                return httpx.Response(200, content=bytes(buf))
            except Exception as exc:
                raise httpx.ConnectError("网络请求失败", request=request) from exc

    return Native()


def reconnected():
    # Called by the Android network callback, outside the engine thread.
    import app

    if ready.is_set() and not failure and available.is_set():
        loop.call_soon_threadsafe(app.reconnect.set)
