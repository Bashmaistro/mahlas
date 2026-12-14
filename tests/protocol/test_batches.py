"""Anthropic Message Batches through the proxy."""

from __future__ import annotations

import json

import httpx
import respx

from mahlas.config import ProxyConfig
from mahlas.proxy.anthropic.pipeline import PseudonymizingPipeline
from mahlas.proxy.app import create_app
from tests.conftest import make_transformer

UP = "https://anthropic.test"


def client(pipe: PseudonymizingPipeline) -> httpx.AsyncClient:
    app = create_app(ProxyConfig(upstream=UP), pipeline=pipe, client=httpx.AsyncClient(base_url=UP))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://proxy")


@respx.mock
async def test_batch_create_and_results() -> None:
    t = make_transformer()
    pipe = PseudonymizingPipeline(t)
    create = respx.post(f"{UP}/v1/messages/batches").mock(
        return_value=httpx.Response(
            200, json={"id": "msgbatch_01", "processing_status": "in_progress"}
        )
    )
    body = {"requests": [
        {"custom_id": f"r{i}", "params": {"model": "m", "max_tokens": 10,
         "messages": [{"role": "user", "content": f"Summarize GlobexLoanService #{i}; mail ahmet@globex.com"}]}}
        for i in range(3)
    ]}  # fmt: skip
    async with client(pipe) as c:
        r = await c.post("/v1/messages/batches", json=body)
    assert r.json()["id"] == "msgbatch_01"
    sent = json.loads(create.calls.last.request.content)
    blob = json.dumps(sent, ensure_ascii=False)
    assert "Globex" not in blob and "ahmet" not in blob
    assert [x["custom_id"] for x in sent["requests"]] == ["r0", "r1", "r2"]
    assert all(x["params"]["system"] for x in sent["requests"])  # note injected per request

    alias = t.forward("GlobexLoanService")
    lines = [
        {"custom_id": "r0", "result": {"type": "succeeded", "message": {
            "type": "message", "content": [{"type": "text", "text": f"{alias} is fine"}]}}},
        {"custom_id": "r1", "result": {"type": "errored", "error": {"type": "error", "error": {
            "type": "invalid_request_error", "message": f"bad {alias}"}}}},
        {"custom_id": "r2", "result": {"type": "expired"}},
    ]  # fmt: skip
    respx.get(f"{UP}/v1/messages/batches/msgbatch_01/results").mock(return_value=httpx.Response(
        200, content="\n".join(json.dumps(x) for x in lines).encode() + b"\n",
        headers={"content-type": "application/binary"}))  # fmt: skip
    async with client(pipe) as c:
        r = await c.get("/v1/messages/batches/msgbatch_01/results")
    got = [json.loads(x) for x in r.content.splitlines() if x.strip()]
    assert got[0]["result"]["message"]["content"][0]["text"] == "GlobexLoanService is fine"
    assert got[1]["result"]["error"]["error"]["message"] == "bad GlobexLoanService"
    assert got[2] == lines[2]


@respx.mock
async def test_batch_leak_guard_and_passthrough_rules() -> None:
    pipe = PseudonymizingPipeline(make_transformer())
    route = respx.post(f"{UP}/v1/messages/batches").mock(return_value=httpx.Response(200, json={}))
    cancel = respx.post(f"{UP}/v1/messages/batches/b1/cancel").mock(
        return_value=httpx.Response(200, json={})
    )
    leaky = {"requests": [{"custom_id": "x", "params": {"messages": [{"role": "user", "content": [
        {"type": "tool_use", "id": "t", "name": "n", "input": {"GlobexKey": 1}}]}]}}]}  # fmt: skip
    async with client(pipe) as c:
        assert (await c.post("/v1/messages/batches", json=leaky)).status_code == 400
        assert (await c.post("/v1/messages/batches/b1/cancel")).status_code == 200
        # A passthrough route with an unexpected body is refused, not forwarded raw.
        r = await c.post("/v1/messages/batches/b1/cancel", content=b'{"note": "Globex"}')
        assert r.status_code == 400
    assert not route.called and cancel.call_count == 1
