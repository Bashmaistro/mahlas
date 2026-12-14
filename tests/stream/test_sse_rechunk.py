"""I7: for any chunking of the SSE byte stream, streaming reverse equals non-streaming reverse."""

from __future__ import annotations

import json
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from mahlas.core.transform import Transformer
from mahlas.proxy.anthropic.sse import SSEParser, serialize
from mahlas.proxy.anthropic.stream import SSEReverser
from mahlas.proxy.anthropic.walk import reverse_message
from tests.conftest import make_transformer

REAL_TEXT = "Kasırga ışıl: GlobexLoanService için IŞIL ile konuştum; ahmet@globex.com 🙂 Initech-v2"
REAL_TOOL = {
    "file_path": "/home/dev/globex/src/GlobexClient.cs",
    "old_string": 'pwd = "hunter2xyz"',
}


def build_stream(
    t: Transformer, text_pieces: list[int], json_pieces: list[int]
) -> tuple[bytes, dict[str, Any]]:
    """An upstream SSE stream carrying pseudonymized content, plus the equivalent message."""
    text = t.forward(REAL_TEXT)
    tool = {k: t.forward(v) for k, v in REAL_TOOL.items()}
    tool_json = json.dumps(tool, ensure_ascii=False)

    def split(s: str, sizes: list[int]) -> list[str]:
        out, i, k = [], 0, 0
        while i < len(s):
            n = sizes[k % len(sizes)] if sizes else len(s)
            out.append(s[i : i + n])
            i += n
            k += 1
        return out

    ev: list[bytes] = [
        serialize(
            "message_start", {"type": "message_start", "message": {"id": "m", "content": []}}
        ),
        serialize(
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "thinking", "thinking": ""},
            },
        ),
        serialize(
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "thinking_delta", "thinking": text[:20]},
            },
        ),
        serialize(
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "signature_delta", "signature": "c2ln"},
            },
        ),
        serialize("content_block_stop", {"type": "content_block_stop", "index": 0}),
        serialize(
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "text", "text": ""},
            },
        ),
    ]
    for p in split(text, text_pieces):
        ev.append(
            serialize(
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": 1,
                    "delta": {"type": "text_delta", "text": p},
                },
            )
        )
        ev.append(serialize("ping", {"type": "ping"}))
    ev.append(serialize("content_block_stop", {"type": "content_block_stop", "index": 1}))
    ev.append(
        serialize(
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 2,
                "content_block": {"type": "tool_use", "id": "toolu_1", "name": "Edit", "input": {}},
            },
        )
    )
    for p in split(tool_json, json_pieces):
        ev.append(
            serialize(
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": 2,
                    "delta": {"type": "input_json_delta", "partial_json": p},
                },
            )
        )
    ev.append(serialize("content_block_stop", {"type": "content_block_stop", "index": 2}))
    ev.append(serialize("message_stop", {"type": "message_stop"}))
    message = {
        "type": "message",
        "content": [
            {"type": "thinking", "thinking": text[:20], "signature": "c2ln"},
            {"type": "text", "text": text},
            {"type": "tool_use", "id": "toolu_1", "name": "Edit", "input": tool},
        ],
    }
    return b"".join(ev), message


def assemble(stream: bytes) -> tuple[dict[str, Any], list[bytes]]:
    """Client-side view: rebuild the message from SSE events."""
    blocks: dict[int, dict[str, Any]] = {}
    json_parts: dict[int, str] = {}
    raw_events = []
    for e in SSEParser().feed(stream):
        raw_events.append(e.raw)
        d = e.json()
        if d["type"] == "content_block_start":
            blocks[d["index"]] = dict(d["content_block"])
        elif d["type"] == "content_block_delta":
            b, delta = blocks[d["index"]], d["delta"]
            if delta["type"] == "text_delta":
                b["text"] += delta["text"]
            elif delta["type"] == "thinking_delta":
                b["thinking"] += delta["thinking"]
            elif delta["type"] == "signature_delta":
                b["signature"] = delta["signature"]
            elif delta["type"] == "input_json_delta":
                json_parts[d["index"]] = json_parts.get(d["index"], "") + delta["partial_json"]
    for i, s in json_parts.items():
        blocks[i]["input"] = json.loads(s)
    return {"type": "message", "content": [blocks[i] for i in sorted(blocks)]}, raw_events


@settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    st.lists(st.integers(1, 7), min_size=1, max_size=6),
    st.lists(st.integers(1, 9), min_size=1, max_size=6),
    st.lists(st.integers(1, 40), min_size=1, max_size=30),
)
def test_i7_any_byte_chunking(
    text_pieces: list[int], json_pieces: list[int], byte_cuts: list[int]
) -> None:
    t = make_transformer()
    upstream, message = build_stream(t, text_pieces, json_pieces)
    r = SSEReverser(t)
    out, pos, k = [], 0, 0
    while pos < len(upstream):  # byte cuts land inside UTF-8 sequences too
        n = byte_cuts[k % len(byte_cuts)]
        out.append(r.feed(upstream[pos : pos + n]))
        pos += n
        k += 1
    out.append(r.close())
    client_msg, raw_events = assemble(b"".join(out))

    expected = reverse_message(message, t.reverse)
    assert client_msg == expected
    assert client_msg["content"][1]["text"] == REAL_TEXT
    assert client_msg["content"][2]["input"] == REAL_TOOL
    # I5: thinking events pass through byte-identical.
    upstream_thinking = [
        e.raw for e in SSEParser().feed(upstream) if b"thinking" in e.raw or b"signature" in e.raw
    ]
    assert all(e in raw_events for e in upstream_thinking)
