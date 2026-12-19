"""Per-content-block streaming reverse (ARCHITECTURE §5.4)."""

from __future__ import annotations

import contextlib
import json
from typing import Any

from mahlas.core.jsonstream import JsonStreamReverser
from mahlas.core.transform import TextReverser, Transformer
from mahlas.proxy.anthropic.sse import Event, SSEParser, serialize
from mahlas.proxy.anthropic.walk import THINKING, deep_all, deep_safe


class _Text:
    def __init__(self, r: TextReverser) -> None:
        self.r = r


class _Tool:
    def __init__(self, t: Transformer) -> None:
        self.json = JsonStreamReverser(t)


class _Pass:
    pass


class _Learn:
    """A tool call that passes unchanged. Its words are known upstream, so they are learned:
    otherwise a word Claude invented comes back to it as an alias."""

    def __init__(self) -> None:
        self.raw: list[str] = []


_Block = _Text | _Tool | _Pass | _Learn


def _delta_event(index: int, delta: dict[str, str]) -> bytes:
    data = {"type": "content_block_delta", "index": index, "delta": delta}
    return serialize("content_block_delta", data)


class SSEReverser:
    """Feed raw upstream SSE bytes, get client bytes. Implements ``StreamReverser``."""

    def __init__(self, t: Transformer) -> None:
        self.t = t
        self.parser = SSEParser()
        self.blocks: dict[int, _Block] = {}
        # False in a shadow workspace (§10.5): the files on disk carry the aliases already, so
        # tool calls must reach the tools as the model wrote them. Text is still reversed.
        self.reverse_tools = True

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
        elif btype in ("tool_use", "server_tool_use") and not self.reverse_tools:
            self.blocks[idx] = _Learn()
            deep_all(block.get("input"), self.t.learn)
            return ev.raw
        elif btype in ("tool_use", "server_tool_use"):
            self.blocks[idx] = _Tool(self.t)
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
            out = state.json.feed(str(delta.get("partial_json", "")))
            if not out:
                return b""
            return serialize(ev.name, {**data, "delta": {**delta, "partial_json": out}})
        if isinstance(state, _Learn) and dtype == "input_json_delta":
            state.raw.append(str(delta.get("partial_json", "")))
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
        elif isinstance(state, _Tool):
            tail = state.json.close()
            if tail:
                out = _delta_event(idx, {"type": "input_json_delta", "partial_json": tail})
        elif isinstance(state, _Learn) and state.raw:
            # A truncated call: nothing is learned, so more is hidden, not less.
            with contextlib.suppress(ValueError):
                deep_all(json.loads("".join(state.raw)), self.t.learn)
        return out + ev.raw
