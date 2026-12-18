import asyncio
import json

import httpx
import pytest

import feeds
import models

SAMPLE = {
    "provider": "wind",
    "mode": "market",
    "key": "mock-in-memory",
    "prompt": "请核对市场风险",
    "confirmed": True,
}
DONE = {"kind": "status-update", "status": {"state": "completed"}}


def invoke(response, payload=None):
    def handle(req):
        assert req.url == models.URLS[(payload or SAMPLE)["provider"]]
        return response(req) if callable(response) else response

    return asyncio.run(models.consult(payload or SAMPLE, httpx.MockTransport(handle)))


def reply(*items):
    return httpx.Response(
        200,
        content="".join(
            "data: " + json.dumps({"result": r}, ensure_ascii=False) + "\r\n\r\n"
            for r in items
        ).encode(),
    )


def artifact(v):
    return {
        "kind": "artifact-update",
        "artifact": {
            "name": "agentResult",
            "parts": [{"kind": "data", "data": {"data": v}}],
        },
    }


@pytest.mark.parametrize(
    "mode,sub",
    [
        ("stock", "equity-deep-research-agent"),
        ("market", "market-monitoring"),
        ("industry", "industry-research"),
        ("macro", "economic-research"),
        ("meeting", "meeting"),
        ("advisor", "advisor"),
    ],
)
def test_official_experts(mode, sub):
    def handle(req):
        assert (
            req.method == "POST"
            and req.headers["authorization"] == "Bearer mock-in-memory"
        )
        d = json.loads(req.content)
        assert d["method"] == "message/stream"
        a, b = d["params"]["message"]["parts"]
        assert a["text"] == SAMPLE["prompt"]
        assert b["data"]["activeSubAgent"] == sub
        assert b["metadata"]["key"] == "Wind.WindSearch.ChatService.A2A"
        assert b"mock-in-memory" not in req.content
        return reply(artifact("结论"), artifact({"markdown": "脚注"}), DONE)

    out = invoke(handle, {**SAMPLE, "mode": mode})
    assert out["answer"] == "结论脚注" and out["status"] == "completed"


def test_resubscribe_no_new_prompt():
    incomplete = invoke(
        reply(
            {
                "kind": "task",
                "id": "task-7",
                "contextId": "cx",
                "status": {"state": "working"},
            },
            artifact("半成品"),
        )
    )
    assert (
        incomplete["status"] == "interrupted" and "半成品" not in incomplete["answer"]
    )

    def resume(req):
        d = json.loads(req.content)
        assert d["method"] == "tasks/resubscribe" and d["params"] == {
            "contextId": "cx",
            "id": "task-7",
        }
        assert SAMPLE["prompt"] not in req.content.decode()
        return reply(artifact("完成"), DONE)

    assert (
        invoke(
            resume,
            {**SAMPLE, "resume": incomplete["task"], "context": incomplete["context"]},
        )["answer"]
        == "完成"
    )


def test_wind_clarification_and_followup():
    answer = invoke(
        reply(
            {
                "kind": "status-update",
                "contextId": "cx1",
                "status": {
                    "state": "input-required",
                    "message": {"parts": [{"kind": "text", "text": "哪一年？"}]},
                },
            }
        )
    )
    assert answer["status"] == "input-required" and answer["answer"] == "哪一年？"

    def check(req):
        msg = json.loads(req.content)["params"]["message"]
        assert msg["contextId"] == "cx1" and msg["parts"][0]["text"] == "2025"
        return reply(artifact("历史数据"), DONE)

    assert (
        invoke(check, {**SAMPLE, "context": answer["context"], "prompt": "2025"})[
            "answer"
        ]
        == "历史数据"
    )


def test_ui_snapshot():
    ui = {
        "children": [
            {"componentName": "A2A.Markdown", "properties": {"text": ["行情", "缺失"]}}
        ]
    }
    a = {"name": "UIState", "parts": [{"kind": "data", "data": {"__ui__": ui}}]}
    assert (
        invoke(
            reply({"kind": "task", "status": {"state": "completed"}, "artifacts": [a]})
        )["answer"]
        == "行情缺失"
    )


@pytest.mark.parametrize("code", [302, 401, 402, 403, 429, 500, 503])
def test_fail_closed(code):
    calls = []

    def fail(r):
        calls.append(str(r.url))
        return httpx.Response(
            code, text="mock-in-memory", headers={"Location": "https://example.com"}
        )

    with pytest.raises(models.Unavailable) as err:
        invoke(fail)
    assert "mock-in-memory" not in str(err.value) and calls == [models.URLS["wind"]]


@pytest.mark.parametrize(
    "patch",
    [
        {"provider": "unknown"},
        {"mode": "write"},
        {"key": "123\n456789"},
        {"confirmed": False},
        {"prompt": " "},
        {"context": "///"},
    ],
)
def test_never_send(patch):
    with pytest.raises(models.Unavailable):
        invoke(lambda _: pytest.fail("unexpected network"), {**SAMPLE, **patch})


def test_untrusted_input():
    for raw in (b"<html>", b"data: {", b"data: [DONE]\n", b"x" * 4000001):
        with pytest.raises(models.Unavailable):
            invoke(httpx.Response(200, content=raw))
    with pytest.raises(models.Unavailable, match="积分"):
        invoke(reply({"isError": True, "message": "积分不足"}))
    with pytest.raises(models.Unavailable):
        invoke(
            reply(
                artifact("test"),
                {"kind": "status-update", "status": {"state": "failed"}},
            )
        )
    x = invoke(reply(artifact("mock-in-memory" + "测" * 100000), DONE))
    assert "mock-in-memory" not in x["answer"] and "96000" in x["answer"]


@pytest.mark.parametrize("provider", ["local", "deepseek"])
def test_other_models(provider):
    def handle(req):
        assert ("authorization" in req.headers) == (provider == "deepseek")
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "示例答复"}}]}
        )

    result = invoke(handle, {**SAMPLE, "provider": provider, "model": "test-model"})
    assert result == {"status": "completed", "answer": "示例答复"}


def test_load_balance_and_cooldown():
    r = feeds.HistoryRoutes()
    a = r.entry("HK", "腾讯日线")
    a["busy"] = 4
    assert r.order("HK", "hk00700")[0] == "Yahoo 收盘价"
    a["busy"] = 0
    assert r.order("HK", "hk00700")[0] == "腾讯日线"
    a["until"] = float("inf")
    assert r.order("HK", "hk00700") == ["Yahoo 收盘价"]
    assert r.order("CN", "sz000977")[0] == "腾讯日线"


def test_truncated_unicode_after_task():
    raw = reply({"kind": "task", "id": "ord1", "contextId": "uid2"}).content
    r = invoke(
        httpx.Response(200, content=raw + b'data: {"result":"' + "潮".encode()[:2])
    )
    assert r["status"] == "interrupted" and r["task"] == "ord1"
    assert r["context"] == "uid2"


def test_replace_artifact():
    r = invoke(
        reply(artifact("旧结论"), {**artifact("修订结论"), "append": False}, DONE)
    )
    assert r["answer"] == "修订结论"
