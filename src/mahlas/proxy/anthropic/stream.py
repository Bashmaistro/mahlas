"""Per-content-block streaming reverse (ARCHITECTURE §5.4)."""

from __future__ import annotations

import json
from typing import Any

from mahlas.core.transform import TextReverser, Transformer
from mahlas.proxy.anthropic.sse import Event, SSEParser, serialize
from mahlas.proxy.anthropic.walk import THINKING, deep_all, deep_safe


class _Text:
    def __init__(self, r: TextReverser) -> None:
        self.r = r


class _Tool:
    def __init__(self) -> None:
        self.parts: list[str] = []


class _Pass:
    pass


_Block = _Text | _Tool | _Pass


def _delta_event(index: int, delta: dict[str, str]) -> bytes:
    data = {"type": "content_block_delta", "index": index, "delta": delta}
    return serialize("content_block_delta", data)


class SSEReverser:
    """Feed raw upstream SSE bytes, get client bytes. Implements ``StreamReverser``."""

    def __init__(self, t: Transformer) -> None:
        self.t = t
        self.parser = SSEParser()
        self.blocks: dict[int, _Block] = {}

    def feed(self, chunk: bytes) -> bytes:
        return b"".join(self._event(e) for e in self.parser.feed(chunk))

    def close(self) -> bytes:
        return self.parser.rest()

    # ------------------------------------------------------------------

    def _event(self, ev: Event) -> bytes:
        try:
            data = ev.json()
        except ValueError:
            return ev.raw
        if not isinstance(data, dict):
            return ev.raw
        typ = data.get("type")
        if typ == "content_block_start":
            return self._start(ev, data)
        if typ == "content_block_delta":
            return self._delta(ev, data)
        if typ == "content_block_stop":
            return self._stop(ev, data)
        return ev.raw  # message_start/delta/stop, ping, error

    def _start(self, ev: Event, data: dict[str, Any]) -> bytes:
        idx = data.get("index")
        block = data.get("content_block")
        if not isinstance(idx, int) or not isinstance(block, dict):
            return ev.raw
        btype = block.get("type")
        if btype in THINKING:
            self.blocks[idx] = _Pass()
            return ev.raw
        block = dict(block)
        if btype == "text":
            r = self.t.text_reverser()
            self.blocks[idx] = _Text(r)
            if isinstance(block.get("text"), str) and block["text"]:
                block["text"] = r.feed(block["text"])
        elif btype in ("tool_use", "server_tool_use"):
            self.blocks[idx] = _Tool()
            if isinstance(block.get("name"), str):
                block["name"] = self.t.reverse(block["name"])
            if "input" in block:
                block["input"] = deep_all(block["input"], self.t.reverse)
        else:
            self.blocks[idx] = _Pass()
            block = deep_safe(block, self.t.reverse)
        return serialize(ev.name, {**data, "content_block": block})

    def _delta(self, ev: Event, data: dict[str, Any]) -> bytes:
        state = self.blocks.get(data.get("index", -1))
        delta = data.get("delta")
        if not isinstance(delta, dict):
            return ev.raw
        dtype = delta.get("type")
        if isinstance(state, _Text) and dtype == "text_delta":
            out = state.r.feed(str(delta.get("text", "")))
            if not out:
                return b""
            return serialize(ev.name, {**data, "delta": {**delta, "text": out}})
        if isinstance(state, _Tool) and dtype == "input_json_delta":
            state.parts.append(str(delta.get("partial_json", "")))
            return b""
        return ev.raw  # thinking, signature, citations deltas

    def _stop(self, ev: Event, data: dict[str, Any]) -> bytes:
        idx = data.get("index", -1)
        state = self.blocks.pop(idx, None)
        out = b""
        if isinstance(state, _Text):
            tail = state.r.flush()
            if tail:
                out = serialize(
                    "content_block_delta",
                    {
                        "type": "content_block_delta",
                        "index": idx,
                        "delta": {"type": "text_delta", "text": tail},
                    },
                )
        elif isinstance(state, _Tool) and state.parts:
            raw = "".join(state.parts)
            value = deep_all(json.loads(raw), self.t.reverse) if raw.strip() else None
            partial = json.dumps(value, ensure_ascii=False) if value is not None else raw
            out = serialize(
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": idx,
                    "delta": {"type": "input_json_delta", "partial_json": partial},
                },
            )
        return out + ev.raw
