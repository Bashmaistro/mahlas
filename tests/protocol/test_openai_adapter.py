"""OpenAI-compatible Chat Completions adapter (ARCHITECTURE §14 M5)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
import respx
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from mahlas.config import ProxyConfig
from mahlas.proxy.anthropic.pipeline import INJECT_NOTE, PseudonymizingPipeline
from mahlas.proxy.anthropic.sse import SSEParser, serialize
from mahlas.proxy.app import create_app
from mahlas.proxy.errors import ProxyError
from mahlas.proxy.openai.stream import ChatSSEReverser
from mahlas.proxy.openai.walk import reverse_chat
from tests.conftest import make_transformer

OPENAI = "https://openai.test"
CANARIES = ["Globex", "globex", "Kasırga", "Initech", "hunter2xyz", "ahmet@globex.com"]


def chat_request(stream: bool = False) -> dict[str, Any]:
    return {
        "model": "gpt-x",
        "stream": stream,
        "messages": [
            {"role": "system", "content": "You help on the Globex loans repo."},
            {"role": "user", "content": [
                {"type": "text", "text": "Fix GlobexLoanService; mail ahmet@globex.com"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBOR"}},
            ]},
            {"role": "assistant", "content": None, "reasoning_content": "Globex stays as is here",
             "tool_calls": [{"id": "call_1", "type": "function", "function": {
                 "name": "read_file", "arguments": json.dumps({"path": "src/GlobexClient.cs"})}}]},
            {"role": "tool", "tool_call_id": "call_1", "content": 'password = "hunter2xyz"\nclass GlobexClient {}'},
        ],
        "tools": [{"type": "function", "function": {
            "name": "search_initech", "description": "Search the Initech wiki",
            "parameters": {"type": "object", "properties": {"q": {"type": "string", "description": "Kasırga query"}},
                           "required": ["q"]}}}],
        "tool_choice": {"type": "function", "function": {"name": "search_initech"}},
        "response_format": {"type": "json_schema", "json_schema": {"name": "r", "schema": {
            "type": "object", "properties": {"summary": {"type": "string", "description": "About Globex"}}}}},
    }  # fmt: skip


def prepare(body: dict[str, Any], **kw: Any) -> tuple[Any, dict[str, Any]]:
    t = make_transformer()
    pipe = PseudonymizingPipeline(t, **kw)
    ctx = pipe.prepare("openai_chat", json.dumps(body).encode())
    return ctx, json.loads(ctx.egress)


def test_request_walker() -> None:
    _, out = prepare(chat_request())
    msgs = out["messages"]
    assert msgs[0] == {"role": "system", "content": INJECT_NOTE}  # note first: stable prefix
    egress = json.dumps(out, ensure_ascii=False)
    for c in CANARIES:
        assert c not in egress, c
    # Reasoning has no signature: a client may put real text there, so it is transformed too.
    assert msgs[3]["reasoning_content"].endswith("stays as is here")
    args = json.loads(msgs[3]["tool_calls"][0]["function"]["arguments"])
    assert list(args) == ["path"] and "Globex" not in args["path"]
    assert msgs[3]["tool_calls"][0]["id"] == "call_1" and msgs[4]["tool_call_id"] == "call_1"
    fn = out["tools"][0]["function"]
    assert fn["parameters"]["required"] == ["q"] and "q" in fn["parameters"]["properties"]
    assert out["tool_choice"]["function"]["name"] == fn["name"] != "search_initech"
    assert msgs[2]["content"][1]["type"] == "image_url"


def test_media_block_and_leak_guard() -> None:
    with pytest.raises(ProxyError):
        prepare(chat_request(), media_policy="block")
    body = chat_request()
    body["messages"][2]["tool_calls"][0]["function"]["arguments"] = json.dumps({"GlobexFlag": True})
    with pytest.raises(ProxyError) as e:
        prepare(body)
    assert "leak guard" in e.value.message and "globex" not in e.value.message.lower()


def _client(pipe: PseudonymizingPipeline) -> httpx.AsyncClient:
    app = create_app(
        ProxyConfig(upstream="https://anthropic.test", openai_upstream=OPENAI),
        pipeline=pipe,
        openai_client=httpx.AsyncClient(base_url=OPENAI),
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://proxy")


@respx.mock
async def test_non_stream_end_to_end() -> None:
    t = make_transformer()
    pipe = PseudonymizingPipeline(t)
    alias_cls = t.forward("GlobexClient")
    secret_view = t.forward('password = "hunter2xyz"').split('"')[1]
    route = respx.post(f"{OPENAI}/v1/chat/completions").mock(return_value=httpx.Response(200, json={
        "id": "c1", "object": "chat.completion", "choices": [{"index": 0, "finish_reason": "tool_calls",
        "message": {"role": "assistant", "content": f"Patched {alias_cls}.", "tool_calls": [
            {"id": "call_2", "type": "function", "function": {"name": "write_file", "arguments":
             json.dumps({"path": f"src/{alias_cls}.cs", "content": f'pw = "{secret_view}"'})}}]}}]}))  # fmt: skip
    async with _client(pipe) as c:
        r = await c.post(
            "/chat/completions", json=chat_request(), headers={"authorization": "Bearer sk"}
        )
    assert route.called  # /chat/completions without /v1 still reaches /v1/chat/completions
    sent = route.calls.last.request.content.decode()
    assert "Globex" not in sent and "hunter2xyz" not in sent
    msg = r.json()["choices"][0]["message"]
    assert msg["content"] == "Patched GlobexClient."
    assert json.loads(msg["tool_calls"][0]["function"]["arguments"]) == {
        "path": "src/GlobexClient.cs", "content": 'pw = "hunter2xyz"'}  # fmt: skip


def chat_stream(text: str, args: str, text_cut: int, arg_cut: int) -> bytes:
    base = {"id": "c", "object": "chat.completion.chunk", "created": 1, "model": "m"}
    ev = [
        serialize(
            None, {**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}}]}
        )
    ]
    for i in range(0, len(text), text_cut):
        ev.append(
            serialize(
                None,
                {**base, "choices": [{"index": 0, "delta": {"content": text[i : i + text_cut]}}]},
            )
        )
    ev.append(serialize(None, {**base, "choices": [{"index": 0, "delta": {"tool_calls": [
        {"index": 0, "id": "call_9", "type": "function", "function": {"name": "edit", "arguments": ""}}]}}]}))  # fmt: skip
    for i in range(0, len(args), arg_cut):
        ev.append(serialize(None, {**base, "choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": args[i : i + arg_cut]}}]}}]}))  # fmt: skip
    ev.append(
        serialize(
            None, {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}
        )
    )
    ev.append(b"data: [DONE]\n\n")
    return b"".join(ev)


def assemble(stream: bytes) -> tuple[str, str, bool]:
    text, args, done = [], [], False
    for e in SSEParser().feed(stream):
        if e.data.strip() == "[DONE]":
            done = True
            continue
        for ch in json.loads(e.data)["choices"]:
            d = ch.get("delta", {})
            text.append(d.get("content") or "")
            for tc in d.get("tool_calls", []):
                args.append(tc.get("function", {}).get("arguments") or "")
    return "".join(text), "".join(args), done


REAL_TEXT = "Kasırga flag lives in GlobexLoanService; ask ahmet@globex.com 🙂"
REAL_ARGS = {"old_string": 'pw = "hunter2xyz"', "path": "src/GlobexClient.cs"}


@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.integers(1, 6), st.integers(1, 9), st.lists(st.integers(1, 30), min_size=1, max_size=20))
def test_stream_any_chunking(text_cut: int, arg_cut: int, byte_cuts: list[int]) -> None:
    t = make_transformer()
    t.forward('password = "hunter2xyz"')
    upstream = chat_stream(t.forward(REAL_TEXT), json.dumps({k: t.forward(v) for k, v in REAL_ARGS.items()}),
                           text_cut, arg_cut)  # fmt: skip
    r = ChatSSEReverser(t)
    out, pos, k = [], 0, 0
    while pos < len(upstream):
        n = byte_cuts[k % len(byte_cuts)]
        out.append(r.feed(upstream[pos : pos + n]))
        pos += n
        k += 1
    out.append(r.close())
    text, args, done = assemble(b"".join(out))
    assert text == REAL_TEXT and json.loads(args) == REAL_ARGS and done


@respx.mock
async def test_models_routing_by_headers() -> None:
    oa = respx.get(f"{OPENAI}/v1/models").mock(
        return_value=httpx.Response(200, json={"data": ["gpt"]})
    )
    an = respx.get("https://anthropic.test/v1/models").mock(
        return_value=httpx.Response(200, json={"data": ["claude"]})
    )
    async with _client(PseudonymizingPipeline(make_transformer())) as c:
        assert (await c.get("/v1/models", headers={"authorization": "Bearer sk"})).json() == {
            "data": ["gpt"]
        }
        assert (
            await c.get("/v1/models", headers={"x-api-key": "k", "anthropic-version": "2023-06-01"})
        ).json() == {"data": ["claude"]}
    assert oa.called and an.called


def test_reverse_chat_error_message() -> None:
    t = make_transformer()
    alias = t.forward("Globex")
    out = reverse_chat({"error": {"message": f"bad {alias}", "type": "x"}}, t.reverse)
    assert out["error"]["message"] == "bad Globex"
