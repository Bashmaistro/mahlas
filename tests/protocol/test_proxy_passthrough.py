"""M0: the proxy forwards traffic unchanged (upstream mocked with respx)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx

from mahlas.config import ProxyConfig
from mahlas.proxy.app import create_app
from mahlas.proxy.recorder import Recorder

UPSTREAM = "https://upstream.test"

SSE = (
    b'event: message_start\ndata: {"type":"message_start","message":{"id":"m1"}}\n\n'
    b'event: content_block_start\ndata: {"type":"content_block_start","index":0,'
    b'"content_block":{"type":"text","text":""}}\n\n'
    b'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,'
    b'"delta":{"type":"text_delta","text":"Hello"}}\n\n'
    b'event: content_block_stop\ndata: {"type":"content_block_stop","index":0}\n\n'
    b'event: message_stop\ndata: {"type":"message_stop"}\n\n'
)


def _client(recorder: Recorder | None = None, **cfg: object) -> httpx.AsyncClient:
    config = ProxyConfig(upstream=UPSTREAM, **cfg)  # type: ignore[arg-type]
    app = create_app(config, recorder=recorder, client=httpx.AsyncClient(base_url=UPSTREAM))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://proxy")


@respx.mock
async def test_messages_non_stream_passthrough() -> None:
    body = {"model": "m", "max_tokens": 5, "messages": [{"role": "user", "content": "hi"}]}
    route = respx.post(f"{UPSTREAM}/v1/messages").mock(
        return_value=httpx.Response(200, json={"type": "message", "content": []})
    )
    async with _client() as c:
        r = await c.post(
            "/v1/messages?beta=true",
            json=body,
            headers={"x-api-key": "k", "anthropic-version": "2023-06-01", "anthropic-beta": "b1"},
        )
    assert r.status_code == 200
    assert r.json() == {"type": "message", "content": []}
    sent = route.calls.last.request
    assert json.loads(sent.content) == body
    assert sent.url.params["beta"] == "true"
    assert sent.headers["x-api-key"] == "k"
    assert sent.headers["anthropic-version"] == "2023-06-01"
    assert sent.headers["anthropic-beta"] == "b1"
    assert sent.headers["host"] == "upstream.test"


@respx.mock
async def test_messages_stream_passthrough() -> None:
    respx.post(f"{UPSTREAM}/v1/messages").mock(
        return_value=httpx.Response(200, content=SSE, headers={"content-type": "text/event-stream"})
    )
    async with _client() as c:
        r = await c.post("/v1/messages", json={"stream": True})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.content == SSE


@respx.mock
async def test_count_tokens_and_models() -> None:
    respx.post(f"{UPSTREAM}/v1/messages/count_tokens").mock(
        return_value=httpx.Response(200, json={"input_tokens": 3})
    )
    respx.get(f"{UPSTREAM}/v1/models").mock(return_value=httpx.Response(200, json={"data": []}))
    async with _client() as c:
        assert (await c.post("/v1/messages/count_tokens", json={})).json() == {"input_tokens": 3}
        assert (await c.get("/v1/models")).json() == {"data": []}


@respx.mock
async def test_upstream_errors_pass_through() -> None:
    err = {"type": "error", "error": {"type": "overloaded_error", "message": "busy"}}
    respx.post(f"{UPSTREAM}/v1/messages").mock(return_value=httpx.Response(529, json=err))
    async with _client() as c:
        r = await c.post("/v1/messages", json={})
    assert r.status_code == 529
    assert r.json() == err


@respx.mock
async def test_unknown_endpoint_blocked_by_default() -> None:
    route = respx.post(f"{UPSTREAM}/v1/complete").mock(return_value=httpx.Response(200))
    async with _client() as c:
        r = await c.post("/v1/complete", json={"prompt": "secret"})
    assert r.status_code == 404
    assert r.json()["type"] == "error"
    assert not route.called


@respx.mock
async def test_unknown_endpoint_passthrough_if_no_body() -> None:
    respx.get(f"{UPSTREAM}/v1/whatever").mock(return_value=httpx.Response(200, json={"ok": 1}))
    blocked = respx.post(f"{UPSTREAM}/v1/whatever").mock(return_value=httpx.Response(200))
    async with _client(unknown_endpoint_policy="passthrough-if-no-body") as c:
        assert (await c.get("/v1/whatever")).json() == {"ok": 1}
        assert (await c.post("/v1/whatever", content=b"x")).status_code == 404
    assert not blocked.called


@respx.mock
async def test_upstream_unreachable_is_anthropic_shaped() -> None:
    respx.post(f"{UPSTREAM}/v1/messages").mock(side_effect=httpx.ConnectError("nope"))
    async with _client() as c:
        r = await c.post("/v1/messages", json={})
    assert r.status_code == 500
    assert r.json()["error"]["type"] == "api_error"


@respx.mock
async def test_recorder_redacts_auth(tmp_path: Path) -> None:
    respx.post(f"{UPSTREAM}/v1/messages").mock(
        return_value=httpx.Response(200, content=SSE, headers={"content-type": "text/event-stream"})
    )
    async with _client(recorder=Recorder(tmp_path)) as c:
        await c.post(
            "/v1/messages", json={"stream": True}, headers={"authorization": "Bearer sk-ant-xyz"}
        )
    files = list(tmp_path.glob("*.json"))
    assert len(files) == 1
    text = files[0].read_text()
    assert "sk-ant-xyz" not in text
    data = json.loads(text)
    assert data["request_headers"]["authorization"] == "<redacted>"
    assert data["response_sse"] == SSE.decode()


@pytest.mark.parametrize(
    ("method", "path", "kind"),
    [
        ("POST", "/v1/messages", "transform:messages"),
        ("POST", "/v1/messages/count_tokens", "transform:count_tokens"),
        ("GET", "/v1/models", "passthrough"),
        ("GET", "/v1/models/claude-x", "passthrough"),
        ("POST", "/v1/messages/batches", "transform:batch_create"),
        ("GET", "/v1/messages/batches/msgbatch_01/results", "transform:batch_results"),
        ("GET", "/v1/messages/batches", "passthrough"),
        ("GET", "/v1/messages/batches/msgbatch_01", "passthrough"),
        ("POST", "/v1/messages/batches/msgbatch_01/cancel", "passthrough"),
        ("DELETE", "/v1/messages/batches/msgbatch_01", "passthrough"),
        ("POST", "/v1/chat/completions", "transform:openai_chat"),
        ("POST", "/v1/responses", "transform:openai_responses"),
        ("POST", "/responses", "transform:openai_responses"),
        ("GET", "/v1/responses/resp_01", "transform:openai_response_get"),
        ("GET", "/v1/responses/resp_01/input_items", "transform:openai_response_items"),
        ("POST", "/v1/responses/resp_01/cancel", "passthrough"),
        ("DELETE", "/v1/responses/resp_01", "passthrough"),
        ("POST", "/v1/responses/compact", "unknown"),
        ("GET", "/v1/messages", "unknown"),
    ],
)
def test_classify(method: str, path: str, kind: str) -> None:
    from mahlas.proxy.app import classify

    assert classify(method, path) == kind
