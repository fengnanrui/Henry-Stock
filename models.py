"""Explicit, single-use research requests. No access to the database or order API."""

import asyncio
import json
import re
import sys
import uuid

import httpx

URLS = {
    "wind": "https://mcp.windalice.com/skills/alice",
    "deepseek": "https://api.deepseek.com/chat/completions",
    "local": "http://127.0.0.1:11434/v1/chat/completions",
}
EXPERTS = {
    "market": "market-monitoring",
    "stock": "equity-deep-research-agent",
    "industry": "industry-research",
    "macro": "economic-research",
    "meeting": "meeting",
    "advisor": "advisor",
}
LIMIT = 4_000_000


class Unavailable(Exception):
    """Only static, non-sensitive messages can be returned to the UI."""


def request_body(provider, mode, text, model):
    if provider == "wind":
        settings = {
            "chatMode": "12",
            "originalChatMode": "4",
            "switchMode": "auto",
            "timezone": "Asia/Shanghai",
            "activeSubAgent": EXPERTS[mode],
        }
        return {
            "jsonrpc": "2.0",
            "id": str(uuid.uuid4()),
            "method": "message/stream",
            "params": {
                "message": {
                    "kind": "message",
                    "messageId": str(uuid.uuid4()),
                    "contextId": str(uuid.uuid4()),
                    "taskId": str(uuid.uuid4()),
                    "role": "user",
                    "parts": [
                        {"kind": "text", "text": text},
                        {
                            "kind": "data",
                            "data": settings,
                            "metadata": {
                                "key": "Wind.WindSearch.ChatService.A2A",
                                "version": "1.0.0",
                            },
                        },
                    ],
                }
            },
        }
    if provider == "deepseek":
        model = "deepseek-flash"
    if not re.fullmatch("[a-zA-Z0-9._/:-]{1,80}", model):
        raise Unavailable("请填写本机已安装的模型名称")
    return {
        "model": model,
        "stream": False,
        "max_tokens": 3000,
        "messages": [{"role": "user", "content": text}],
    }


def events(raw):
    try:
        text = raw.decode("utf-8-sig").strip()
    except UnicodeDecodeError as exc:
        # A dropped SSE stream can end in a partial multibyte character.
        if exc.end != len(raw) or exc.reason != "unexpected end of data":
            raise
        text = raw[: exc.start].decode("utf-8-sig").strip() + "…"

    if text.startswith(("{", "[")):
        data = json.loads(text)
        yield from data if isinstance(data, list) else [data]
        return
    parts = []
    for line in [*text.splitlines(), ""]:
        if line.startswith("data:"):
            parts.append(line[5:].lstrip())
        elif not line and parts:
            body = "\n".join(parts)
            parts = []
            if body.strip() and body.strip() != "[DONE]":
                yield json.loads(body)


def markdown(node, level=0):
    if level > 24 or not isinstance(node, dict):
        return
    if node.get("componentName") == "A2A.Markdown":
        t = node.get("properties", {}).get("text")
        if isinstance(t, list):
            t = "".join(x for x in t if isinstance(x, str))
        if isinstance(t, str) and t.strip():
            yield t
    for child in node.get("children", []) or []:
        yield from markdown(child, level + 1)


def classify_error(obj):
    text = str(obj).lower()
    for pattern, hint in [
        ("额度|配额|quota|limit exceeded", "Alice 额度用尽或限频，请核对服务权限"),
        ("积分|余额|points|credits", "Alice 积分不足，请到官方平台核实"),
        ("并发|concurren", "Alice 已达到并发限制，请等待其他任务完成"),
        ("auth|key|token|登录|授权", "Alice 认证失败，请检查 Key 和专家权限"),
    ]:
        if re.search(pattern, text):
            return hint
    return "Alice 请求未完成，请在官方平台核实任务状态"


def text_value(v):
    if isinstance(v, str):
        return v
    if isinstance(v, list):
        return "\n".join(text_value(x) for x in v[:60])
    if isinstance(v, dict):
        for k in ("text", "markdown", "answer", "content", "result", "data", "body"):
            if k in v:
                return text_value(v[k])
    return ""


def extract(raw, refs):

    state = None
    chunks = []
    ui = []
    for event in events(raw):
        if event.get("error"):
            raise Unavailable(classify_error(event["error"]))
        result = event.get("result") or {}
        if result.get("isError"):
            raise Unavailable(classify_error(result))
        if result.get("kind") in ("task", "status-update", "artifact-update"):
            refs["accepted"] = True
            task = result.get("taskId") or (
                result.get("id") if result["kind"] == "task" else None
            )
            if task:
                refs["task"] = task
            if result.get("contextId"):
                refs["context"] = result["contextId"]
        status = result.get("status") or {}
        if status.get("state"):
            state = status["state"]
        if state in {
            "failed",
            "rejected",
            "canceled",
            "cancelled",
            "auth-required",
        }:
            raise Unavailable(classify_error(status))
        artifacts = result.get("artifacts") or []
        if result.get("artifact"):
            artifacts = [result["artifact"]]
        for a in artifacts:
            block = []
            for part in a.get("parts", []):
                d = part.get("data") or {}
                if a.get("name") == "UIState":
                    notes = list(markdown(d.get("__ui__", d)))
                    if notes:
                        ui = notes
                elif a.get("name") == "agentResult":
                    v = d.get("data")
                    v = text_value(v)
                    if isinstance(v, str) and v.strip():
                        block.append(v)
                if part.get("kind") == "text" and isinstance(part.get("text"), str):
                    block.append(part["text"])
            if block:
                if (
                    result.get("kind") == "task"
                    or result.get("append", a.get("append")) is False
                ):
                    chunks = block
                else:
                    chunks.extend(block)
        if state in ("completed", "input-required") and not chunks:
            for part in (status.get("message") or {}).get("parts", []):
                if part.get("kind") == "text":
                    chunks.append(part.get("text", ""))
    if state not in {"completed", "input-required"}:
        if refs.get("accepted"):
            refs["resume"] = True
            return "未收到完成回执。可以续接原任务，不会重新发送研究问题。"
        raise Unavailable("未收到 Alice 完成回执，未采用中间内容")
    refs["question"] = state == "input-required"
    answer = "".join(chunks) or "\n\n".join(ui)
    if re.search(r"当日额度已|积分不足|积分已用完|最大同步执行任务", answer[:350]):
        raise Unavailable(classify_error(answer))
    return answer


async def exchange(provider, key, payload, transport):
    if hasattr(sys, "getandroidapilevel"):
        if provider == "local":
            raise Unavailable("手机请使用本机规则或外部研究接口")
        from java import jclass

        feed = jclass("local.guanchao.Feed")
        result = bytes(await asyncio.to_thread(feed.consult, provider, key, payload))
        return int.from_bytes(result[:2], "big"), result[2:]
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if provider != "local":
        headers["Authorization"] = "Bearer " + key
    async with (
        httpx.AsyncClient(
            trust_env=False, transport=transport, follow_redirects=False, timeout=70
        ) as client,
        client.stream("POST", URLS[provider], headers=headers, content=payload) as r,
    ):
        if r.status_code != 200:
            return r.status_code, b""
        buf = bytearray()
        try:
            async for part in r.aiter_bytes():
                if len(buf) + len(part) > LIMIT:
                    raise Unavailable("研究结果超过大小限制，请缩小问题范围")
                buf.extend(part)
        except httpx.TransportError:
            if provider != "wind" or not buf:
                raise
        return 200, bytes(buf)


async def consult(data, transport=None):
    if not isinstance(data, dict):
        raise Unavailable("请求格式有误")
    provider, mode, key, prompt, model = [
        data.get(k, "") for k in ("provider", "mode", "key", "prompt", "model")
    ]
    if (
        not all(isinstance(x, str) for x in (provider, mode, key, prompt, model))
        or provider not in URLS
        or mode not in EXPERTS
        or not 1 <= len(prompt.strip()) <= 5000
        or data.get("confirmed") is not True
    ):
        raise Unavailable("请先预览并确认研究请求")
    if provider != "local" and not re.fullmatch(r"[!-~]{8,512}", key):
        raise Unavailable("缺少有效 API Key，请在本机输入")
    body = request_body(provider, mode, prompt, model)
    refs = {}
    if provider == "wind":
        msg = body["params"]["message"]
        context = data.get("context") or msg["contextId"]
        task = data.get("resume") or msg["taskId"]
        if not all(
            isinstance(x, str) and re.fullmatch("[A-Za-z0-9_.:-]{1,128}", x)
            for x in (task, context)
        ):
            raise Unavailable("无效的任务标识")
        msg["contextId"] = context
        refs = {"task": task, "context": context}
        if data.get("resume"):
            if not data.get("context"):
                raise Unavailable("缺少会话标识")
            body.update(
                method="tasks/resubscribe", params={"id": task, "contextId": context}
            )
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    try:
        code, raw = await asyncio.wait_for(
            exchange(provider, key, payload, transport), 80
        )
        if code != 200:
            raise Unavailable(
                {
                    401: "密钥或授权无效",
                    403: "账户无此权限",
                    402: "请核对账户余额与积分",
                    429: "请求限频或配额不足",
                }.get(code, "研究服务不可用，未重发")
            )
        if provider == "wind":
            try:
                result = extract(raw, refs)
            except (json.JSONDecodeError, UnicodeDecodeError):
                if not refs.get("accepted"):
                    raise
                refs["resume"] = True
                result = "响应中断，可以续接原研究任务。"
        else:
            result = json.loads(raw)["choices"][0]["message"]["content"]
        if not isinstance(result, str) or not result.strip():
            raise Unavailable("没有可展示的研究正文")
        if key:
            result = result.replace(key, "[已隐藏]")
        ref = {
            k: v
            for k, v in refs.items()
            if k in ("task", "context")
            and isinstance(v, str)
            and re.fullmatch("[A-Za-z0-9_.:-]{1,128}", v)
            and (not key or key not in v)
        }
        return {
            "answer": result[:96000]
            + ("（仅显示前 96000 字）" if len(result) > 96000 else ""),
            "status": "interrupted"
            if refs.get("resume")
            else "input-required"
            if refs.get("question")
            else "completed",
            **ref,
        }
    except Unavailable:
        raise
    except Exception as e:
        raise Unavailable("连接失败、超时或响应不完整，未自动重发") from e


async def connectivity(transport=None):
    """No key, no prompt, no redirects. Only indicates endpoint reachability."""
    try:
        if hasattr(sys, "getandroidapilevel"):
            from java import jclass

            status = await asyncio.wait_for(
                asyncio.to_thread(jclass("local.guanchao.Feed").windCheck), 12
            )
        else:
            async with httpx.AsyncClient(
                transport=transport, trust_env=False, timeout=8, follow_redirects=False
            ) as c:
                status = (await c.head(URLS["wind"])).status_code
        return {"status": int(status), "ok": status in (200, 204, 401, 403, 405)}
    except Exception:
        return {"ok": False, "status": 0}
