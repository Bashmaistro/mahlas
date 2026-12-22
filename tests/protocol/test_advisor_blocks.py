"""Advisor tool blocks come from upstream and must round-trip verbatim, like thinking blocks.

API docs (advisor tool, 2026-03-01 beta): "Round-trip the result blocks verbatim."
The plaintext advice is written from the pseudonymized transcript, so it holds
only pseudonyms; the encrypted variant cannot be read at all.
"""

from __future__ import annotations

import json
from typing import Any

from mahlas.core.transform import Transformer
from mahlas.proxy.anthropic.pipeline import PseudonymizingPipeline
from mahlas.proxy.anthropic.sse import SSEParser, serialize
from mahlas.proxy.anthropic.stream import SSEReverser
from tests.conftest import make_transformer


def advisor_blocks(t: Transformer) -> list[dict[str, Any]]:
    alias = t.forward("GlobexLoanService")
    return [
        {"type": "server_tool_use", "id": "srvtoolu_1", "name": "advisor", "input": {}},
        {"type": "advisor_tool_result", "tool_use_id": "srvtoolu_1",
         "content": {"type": "advisor_result", "text": f"Split {alias} before touching the rates."}},
        {"type": "advisor_tool_result", "tool_use_id": "srvtoolu_2",
         "content": {"type": "advisor_redacted_result", "encrypted_content": "EqQBCkYIBRgCIiQ5ZjE0"}},
    ]  # fmt: skip


def test_request_keeps_advisor_results_verbatim() -> None:
    t = make_transformer()
    blocks = advisor_blocks(t)
    body = {
        "model": "m",
        "tools": [{"type": "advisor_20260301", "name": "advisor", "model": "claude-opus-5-6"}],
        "messages": [
            {"role": "user", "content": "Refactor GlobexLoanService"},
            {
                "role": "assistant",
                "content": [{"type": "text", "text": "Asking the advisor."}, *blocks],
            },
            {"role": "user", "content": "go on"},
        ],
    }
    ctx = PseudonymizingPipeline(t).prepare("messages", json.dumps(body).encode())
    out = json.loads(ctx.egress)
    sent = out["messages"][1]["content"]
    assert sent[1:] == blocks  # byte-for-byte the blocks upstream produced
    assert json.dumps(sent[2]) == json.dumps(blocks[1])
    assert out["tools"][0] == body["tools"][0]


def test_responses_keep_advisor_results_verbatim() -> None:
    t = make_transformer()
    blocks = advisor_blocks(t)
    msg = {
        "type": "message",
        "content": [*blocks, {"type": "text", "text": t.forward("Done with GlobexLoanService.")}],
    }
    ctx = PseudonymizingPipeline(t).prepare("messages", b'{"messages": []}')
    got = json.loads(ctx.reverse_body(json.dumps(msg).encode(), 200))
    assert got["content"][:3] == blocks
    assert got["content"][3]["text"] == "Done with GlobexLoanService."

    # Streaming: the result arrives whole in content_block_start; it must pass unchanged.
    events = [serialize("message_start", {"type": "message_start", "message": {"id": "m"}})]
    for i, b in enumerate(blocks):
        events.append(
            serialize(
                "content_block_start",
                {"type": "content_block_start", "index": i, "content_block": b},
            )
        )
        events.append(serialize("content_block_stop", {"type": "content_block_stop", "index": i}))
    upstream = b"".join(events)
    r = SSEReverser(t)
    out = b"".join(r.feed(upstream[i : i + 7]) for i in range(0, len(upstream), 7)) + r.close()
    starts = [
        json.loads(e.data)["content_block"]
        for e in SSEParser().feed(out)
        if e.name == "content_block_start"
    ]
    assert starts == blocks
