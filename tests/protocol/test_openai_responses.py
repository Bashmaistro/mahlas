"""OpenAI Responses API adapter (Codex CLI's default wire API)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
import respx
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from mahlas.config import ProxyConfig
from mahlas.core.transform import Transformer
from mahlas.proxy.anthropic.pipeline import INJECT_NOTE, PseudonymizingPipeline
from mahlas.proxy.anthropic.sse import SSEParser, serialize
from mahlas.proxy.app import create_app
from mahlas.proxy.errors import ProxyError
from mahlas.proxy.openai.responses_stream import ResponsesSSEReverser
from tests.conftest import make_transformer

OPENAI = "https://openai.test"
CANARIES = ["Globex", "globex", "Kasırga", "Initech", "hunter2xyz", "ahmet@globex.com"]
REASONING = {
    "type": "reasoning",
    "id": "rs_1",
    "summary": [{"type": "summary_text", "text": "Thinking about Globex"}],
    "encrypted_content": "gAAAAB-opaque-Globex-blob",
}
PATCH = "*** Begin Patch\n*** Update File: src/GlobexClient.cs\n-class GlobexClient\n+class GlobexClientV2\n*** End Patch"


def codex_request(stream: bool = False) -> dict[str, Any]:
    return {
        "model": "gpt-x",
        "stream": stream,
        "store": False,
        "instructions": "You are a coding agent working in /home/dev/globex-loans.",
        "input": [
            {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "Repo: Globex loans"}]},
            {"type": "message", "role": "user", "content": [
                {"type": "input_text", "text": "Fix GlobexLoanService; mail ahmet@globex.com"},
                {"type": "input_image", "image_url": "data:image/png;base64,iVBOR"},
            ]},
            REASONING,
            {"type": "function_call", "call_id": "call_1", "name": "shell",
             "arguments": json.dumps({"command": ["cat", "src/GlobexClient.cs"], "workdir": "/home/dev/globex-loans"})},
            {"type": "function_call_output", "call_id": "call_1", "output": 'password = "hunter2xyz"\nclass GlobexClient {}'},
            {"type": "custom_tool_call", "call_id": "call_2", "name": "apply_patch", "input": PATCH},
            {"type": "custom_tool_call_output", "call_id": "call_2", "output": "Done: src/GlobexClient.cs"},
            {"type": "local_shell_call", "call_id": "call_3", "id": "lsh_1", "status": "completed",
             "action": {"type": "exec", "command": ["ls", "/home/dev/globex-loans"], "working_directory": "/home/dev/globex-loans"}},
            {"type": "local_shell_call_output", "call_id": "call_3", "output": "Kasırga.md"},
            {"type": "item_reference", "id": "msg_0"},
        ],
        "tools": [
            {"type": "function", "name": "search_initech", "description": "Search the Initech wiki",
             "parameters": {"type": "object", "properties": {"q": {"type": "string", "description": "Kasırga query"}}, "required": ["q"]}},
            {"type": "custom", "name": "apply_patch", "description": "Edit Globex files", "format": {"type": "text"}},
        ],
        "tool_choice": {"type": "function", "name": "search_initech"},
        "text": {"format": {"type": "json_schema", "name": "r", "schema": {"type": "object", "properties": {"s": {"type": "string", "description": "About Globex"}}}}},
    }  # fmt: skip


def prepare(
    body: dict[str, Any], t: Transformer | None = None, **kw: Any
) -> tuple[Any, dict[str, Any]]:
    pipe = PseudonymizingPipeline(t or make_transformer(), **kw)
    ctx = pipe.prepare("openai_responses", json.dumps(body).encode())
    return ctx, json.loads(ctx.egress)


def test_request_walker() -> None:
    _, out = prepare(codex_request())
    items = out["input"]
    assert items[2] == REASONING  # untouched: travels with encrypted_content
    without_reasoning = json.dumps(
        {**out, "input": [i for i in items if i.get("type") != "reasoning"]}, ensure_ascii=False
    )
    for c in CANARIES:
        assert c not in without_reasoning, c
    assert out["instructions"].endswith(INJECT_NOTE)
    args = json.loads(items[3]["arguments"])
    assert list(args) == ["command", "workdir"] and args["command"][0] == "cat"
    assert items[3]["call_id"] == items[4]["call_id"] == "call_1"
    assert items[5]["input"].startswith("*** Begin Patch\n*** Update File: src/")
    assert items[5]["input"].count("\n") == PATCH.count("\n")  # patch lines intact
    assert items[7]["action"]["type"] == "exec" and items[7]["action"]["command"][0] == "ls"
    assert items[9] == {"type": "item_reference", "id": "msg_0"}
    assert out["tools"][0]["parameters"]["required"] == ["q"]
    assert out["tool_choice"]["name"] == out["tools"][0]["name"] != "search_initech"
    assert out["tools"][1]["name"] == "apply_patch"  # ordinary words stay readable


def test_media_block_and_leak_guard() -> None:
    with pytest.raises(ProxyError):
        prepare(codex_request(), media_policy="block")
    body = codex_request()
    body["input"][3]["arguments"] = json.dumps({"GlobexFlag": True})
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
async def test_non_stream_retrieve_and_items() -> None:
    t = make_transformer()
    pipe = PseudonymizingPipeline(t)
    a = t.forward("GlobexClient")
    response = {
        "id": "resp_1", "object": "response", "status": "completed",
        "instructions": t.forward("You are working in /home/dev/globex-loans."),
        "output": [
            REASONING,
            {"type": "message", "id": "msg_1", "role": "assistant", "content": [
                {"type": "output_text", "text": f"Patched {a}.", "annotations": []}]},
            {"type": "function_call", "id": "fc_1", "call_id": "call_9", "name": "shell",
             "arguments": json.dumps({"command": ["grep", "-r", a, "src"]})},
            {"type": "custom_tool_call", "id": "ct_1", "call_id": "call_10", "name": "apply_patch",
             "input": t.forward(PATCH)},
        ],
    }  # fmt: skip
    create = respx.post(f"{OPENAI}/v1/responses").mock(
        return_value=httpx.Response(200, json=response)
    )
    respx.get(f"{OPENAI}/v1/responses/resp_1").mock(return_value=httpx.Response(200, json=response))
    respx.get(f"{OPENAI}/v1/responses/resp_1/input_items").mock(return_value=httpx.Response(200, json={
        "object": "list", "data": [{"type": "message", "role": "user", "content": [
            {"type": "input_text", "text": f"Fix {a}"}]}]}))  # fmt: skip
    cancel = respx.post(f"{OPENAI}/v1/responses/resp_1/cancel").mock(
        return_value=httpx.Response(200, json={})
    )
    async with _client(pipe) as c:
        r = await c.post("/responses", json=codex_request(), headers={"authorization": "Bearer sk"})
        got = await c.get("/v1/responses/resp_1")
        items = await c.get("/v1/responses/resp_1/input_items")
        await c.post("/v1/responses/resp_1/cancel")
    sent = create.calls.last.request.content.decode()
    assert "hunter2xyz" not in sent and "ahmet@globex.com" not in sent
    for body in (r.json(), got.json()):
        out = body["output"]
        assert out[0] == REASONING
        assert out[1]["content"][0]["text"] == "Patched GlobexClient."
        assert json.loads(out[2]["arguments"]) == {"command": ["grep", "-r", "GlobexClient", "src"]}
        assert out[3]["input"] == PATCH
        assert body["instructions"] == "You are working in /home/dev/globex-loans."
    assert items.json()["data"][0]["content"][0]["text"] == "Fix GlobexClient"
    assert cancel.called


REAL_TEXT = "Kasırga flag lives in GlobexLoanService; ask ahmet@globex.com 🙂"
REAL_ARGS = {"command": ["grep", "-rn", "GlobexClient", "src"], "workdir": "/home/dev/globex-loans"}


ENDS_WITH_ALIAS = "The flag belongs to Kasırga"  # held back until .done: forces an inserted delta


def responses_stream(
    t: Transformer, text_cut: int, arg_cut: int, real_text: str = REAL_TEXT
) -> bytes:
    text = t.forward(real_text)
    args = json.dumps(
        {
            k: (t.forward(v) if isinstance(v, str) else [t.forward(x) for x in v])
            for k, v in REAL_ARGS.items()
        }
    )
    patch = t.forward(PATCH)
    seq = iter(range(1000))
    ev: list[bytes] = []

    def add(data: dict[str, Any]) -> None:
        data["sequence_number"] = next(seq)
        ev.append(serialize(data["type"], data))

    msg = {
        "type": "message",
        "id": "msg_1",
        "role": "assistant",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    }
    fc = {
        "type": "function_call",
        "id": "fc_1",
        "call_id": "c1",
        "name": "shell",
        "arguments": args,
    }
    ct = {
        "type": "custom_tool_call",
        "id": "ct_1",
        "call_id": "c2",
        "name": "apply_patch",
        "input": patch,
    }
    add(
        {
            "type": "response.created",
            "response": {"id": "r", "object": "response", "status": "in_progress", "output": []},
        }
    )
    add({"type": "response.output_item.added", "output_index": 0, "item": REASONING})
    add(
        {
            "type": "response.reasoning_summary_text.delta",
            "output_index": 0,
            "item_id": "rs_1",
            "summary_index": 0,
            "delta": "Globex",
        }
    )
    add({"type": "response.output_item.done", "output_index": 0, "item": REASONING})
    add({"type": "response.output_item.added", "output_index": 1, "item": {**msg, "content": []}})
    add(
        {
            "type": "response.content_part.added",
            "output_index": 1,
            "item_id": "msg_1",
            "content_index": 0,
            "part": {"type": "output_text", "text": ""},
        }
    )
    for i in range(0, len(text), text_cut):
        add(
            {
                "type": "response.output_text.delta",
                "output_index": 1,
                "item_id": "msg_1",
                "content_index": 0,
                "delta": text[i : i + text_cut],
                "logprobs": [],
            }
        )
    add(
        {
            "type": "response.output_text.done",
            "output_index": 1,
            "item_id": "msg_1",
            "content_index": 0,
            "text": text,
        }
    )
    add(
        {
            "type": "response.content_part.done",
            "output_index": 1,
            "item_id": "msg_1",
            "content_index": 0,
            "part": {"type": "output_text", "text": text},
        }
    )
    add({"type": "response.output_item.done", "output_index": 1, "item": msg})
    add({"type": "response.output_item.added", "output_index": 2, "item": {**fc, "arguments": ""}})
    for i in range(0, len(args), arg_cut):
        add(
            {
                "type": "response.function_call_arguments.delta",
                "output_index": 2,
                "item_id": "fc_1",
                "delta": args[i : i + arg_cut],
            }
        )
    add(
        {
            "type": "response.function_call_arguments.done",
            "output_index": 2,
            "item_id": "fc_1",
            "arguments": args,
        }
    )
    add({"type": "response.output_item.done", "output_index": 2, "item": fc})
    add({"type": "response.output_item.added", "output_index": 3, "item": {**ct, "input": ""}})
    for i in range(0, len(patch), text_cut + 2):
        add(
            {
                "type": "response.custom_tool_call_input.delta",
                "output_index": 3,
                "item_id": "ct_1",
                "delta": patch[i : i + text_cut + 2],
            }
        )
    add(
        {
            "type": "response.custom_tool_call_input.done",
            "output_index": 3,
            "item_id": "ct_1",
            "input": patch,
        }
    )
    add({"type": "response.output_item.done", "output_index": 3, "item": ct})
    add(
        {
            "type": "response.completed",
            "response": {
                "id": "r",
                "object": "response",
                "status": "completed",
                "output": [REASONING, msg, fc, ct],
            },
        }
    )
    return b"".join(ev)  # fmt: skip


@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    st.integers(1, 6),
    st.integers(1, 9),
    st.lists(st.integers(1, 40), min_size=1, max_size=20),
    st.sampled_from([REAL_TEXT, ENDS_WITH_ALIAS]),
)
def test_stream_any_chunking(
    text_cut: int, arg_cut: int, byte_cuts: list[int], real_text: str
) -> None:
    t = make_transformer()
    upstream = responses_stream(t, text_cut, arg_cut, real_text)
    r = ResponsesSSEReverser(t)
    out, pos, k = [], 0, 0
    while pos < len(upstream):
        n = byte_cuts[k % len(byte_cuts)]
        out.append(r.feed(upstream[pos : pos + n]))
        pos += n
        k += 1
    out.append(r.close())

    events = [e for e in SSEParser().feed(b"".join(out))]
    data = [json.loads(e.data) for e in events]
    assert all(e.name == d["type"] for e, d in zip(events, data, strict=True))
    seqs = [d["sequence_number"] for d in data]
    assert seqs == sorted(set(seqs))  # strictly increasing and unique after insertions

    text = "".join(d["delta"] for d in data if d["type"] == "response.output_text.delta")
    args = "".join(
        d["delta"] for d in data if d["type"] == "response.function_call_arguments.delta"
    )
    patch = "".join(
        d["delta"] for d in data if d["type"] == "response.custom_tool_call_input.delta"
    )
    assert text == real_text and json.loads(args) == REAL_ARGS and patch == PATCH
    if real_text == ENDS_WITH_ALIAS:
        assert r.offset >= 1 and len(events) > len(
            SSEParser().feed(upstream)
        )  # a tail was inserted
    done = {d["type"]: d for d in data}
    assert done["response.output_text.done"]["text"] == real_text
    assert json.loads(done["response.function_call_arguments.done"]["arguments"]) == REAL_ARGS
    assert done["response.custom_tool_call_input.done"]["input"] == PATCH
    final = done["response.completed"]["response"]["output"]
    assert (
        final[0] == REASONING
        and final[1]["content"][0]["text"] == real_text
        and final[3]["input"] == PATCH
    )
    summary = [d for d in data if d["type"] == "response.reasoning_summary_text.delta"]
    assert summary[0]["delta"] == "Globex"  # reasoning passes through untouched
