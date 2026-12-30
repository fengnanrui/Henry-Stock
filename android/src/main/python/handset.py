"""Run the same ASGI application in process. Never bind a device port."""

import asyncio
import json
import os
import re
import threading
import traceback
from datetime import datetime, timedelta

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


def visible(value, screen=True):
    global foreground
    foreground = value
    if ready.is_set() and not failure:
        import app

        loop.call_soon_threadsafe(app.mirror.set_background, not screen)


def fresh_alert(now, row):
    # The display stamp omits the year. US sessions can cross midnight in
    # Beijing, including Dec 31 -> Jan 1. Only legacy rows lack a trading day.
    stamp = row[1]
    if not isinstance(stamp, str) or not re.fullmatch(
        r"\d\d-\d\d \d\d:\d\d:\d\d", stamp
    ):
        return False
    today = now.date()
    for day in (today, today - timedelta(days=1)):
        if day.isoformat()[5:] != stamp[:5]:
            continue
        if len(row) > 4 and row[4] not in (
            day.isoformat(),
            (day - timedelta(days=1)).isoformat(),
        ):
            return False
        try:
            at = datetime.fromisoformat(f"{day}T{stamp[6:]}").replace(tzinfo=now.tzinfo)
        except ValueError:
            return False
        return 0 <= (now - at).total_seconds() <= 30
    return False


async def notification_batch(app, after, latest):
    # Page through the local outbox. A page boundary says nothing about age.
    stale = total = 0
    through = after
    now = app.mirror.alert_now() if hasattr(app, "mirror") else app.now()
    recent = {}
    while after < latest:
        rows = await app.alert_page(after, latest)
        if not rows or rows[-1][0] <= after:
            return []
        total += len(rows)
        after = rows[-1][0]
        for row in rows:
            ident, _, msg, key = row[:4]
            # Keep only the final phase of each plan, including a NAS plan.
            plan = key.rsplit("-", 1)[0] if key.startswith("scan82-") else ident
            recent.pop(plan, None)
            if fresh_alert(now, row):
                recent[plan] = (ident, msg)
            else:
                stale += 1
                through = ident
    if len(recent) + bool(stale) > 8:
        # Pack complete lines with room for the header. Android measures
        # text in UTF-16 units. Only the final post can acknowledge the tail.
        summary = f"已同步 {total} 条信号，{len(recent)} 条新提醒。请打开信号记录核对。"
        # The locked device truncated EXTRA_BIG_TEXT at 1024 UTF-16 units.
        budget = 1024 - len(summary.encode("utf-16-le")) // 2
        posts, lines, units = [], [], 0
        for ident, msg in recent.values():
            size = 1 + len(msg.encode("utf-16-le")) // 2
            if lines and units + size > budget:
                posts.append((last, "\n".join([summary, *lines])))
                if len(posts) == 8:
                    return posts
                lines, units = [], 0
            lines.append(msg)
            units += size
            last = ident
        posts.append((latest, "\n".join([summary, *lines])))
        return posts
    posts = list(recent.values())
    if stale:
        summary = f"已恢复同步 · {stale} 条历史信号，请打开信号记录核对最新状态"
        posts.append((through, summary))
    return sorted(posts)


def watch_status(tick, pending):
    if pending:
        return "交易提示未送达，请检查系统通知权限及提示通道"
    remote = tick.get("nas", {})
    if remote.get("mode") == "nas":
        if not remote.get("connected"):
            return "尚未连通 NAS，等待恢复，期间可能漏报"
        if remote.get("stale"):
            return "NAS 行情暂停，等待新的有效报价"
        return "NAS 已连接，锁屏时继续接收模拟提醒"
    if tick.get("old", True):
        return "本机等待有效行情，期间可能漏报"
    return "本机监测中，锁屏时继续判断模拟买卖条件"


async def deliver(app, callback, state, tick=None):
    """Advance the durable cursor only after Android accepts the post."""
    latest = (tick if tick is not None else await app.tick())["last"]
    if latest <= state["last"]:
        return
    posts = await notification_batch(app, state["last"], latest)
    for index, (ident, msg) in enumerate(posts):
        if index:
            await asyncio.sleep(0.2)
        try:
            # Android checks active notifications before acknowledging each post.
            accepted = await asyncio.to_thread(callback.push, int(ident), str(msg))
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
        last_status = None
        while True:
            if foreground:
                async with app.lifespan(app.app):
                    available.set()
                    while foreground:
                        tick = await app.tick()
                        await deliver(app, callback, delivery, tick)
                        status = watch_status(tick, delivery["pending"])
                        if status != last_status:
                            callback.session(status)
                            last_status = status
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
        loop.call_soon_threadsafe(
            app.mirror.kick.set if app.mirror.paired else app.reconnect.set
        )
