"""Streaming reverse for Chat Completions SSE (``data: {...}`` chunks, ``data: [DONE]``)."""

from __future__ import annotations

import json
from typing import Any

from mahlas.core.jsonstream import JsonStreamReverser
from mahlas.core.transform import TextReverser, Transformer
from mahlas.proxy.anthropic.sse import Event, SSEParser, serialize
from mahlas.proxy.openai.walk import TEXT_FIELDS

_TEMPLATE_KEYS = ("id", "object", "created", "model", "system_fingerprint", "service_tier")


class ChatSSEReverser:
    def __init__(self, t: Transformer) -> None:
        self.t = t
        self.parser = SSEParser()
        self.text: dict[tuple[int, str], TextReverser] = {}  # (choice, field)
        self.args: dict[tuple[int, int], JsonStreamReverser] = {}
        self.template: dict[str, Any] = {"object": "chat.completion.chunk"}

    def feed(self, chunk: bytes) -> bytes:
        return b"".join(self._event(e) for e in self.parser.feed(chunk))

    def close(self) -> bytes:
        return self._flush_all() + self.parser.rest()

    # ------------------------------------------------------------------

    def _event(self, ev: Event) -> bytes:
        if ev.data.strip() == "[DONE]":
            return self._flush_all() + ev.raw
        try:
            data = json.loads(ev.data)
        except ValueError:
            return ev.raw
        if not isinstance(data, dict) or not isinstance(data.get("choices"), list):
            return ev.raw
        self.template = {k: data[k] for k in _TEMPLATE_KEYS if k in data}
        prefix = b""
        choices = []
        for choice in data["choices"]:
            if not isinstance(choice, dict):
                choices.append(choice)
                continue
            idx = int(choice.get("index", 0))
            delta = dict(choice.get("delta") or {})
            for field in TEXT_FIELDS:
                if isinstance(delta.get(field), str):
                    r = self.text.setdefault((idx, field), self.t.text_reverser())
                    delta[field] = r.feed(delta[field])
            if isinstance(delta.get("tool_calls"), list):
                delta["tool_calls"] = [self._tool_delta(idx, tc) for tc in delta["tool_calls"]]
            if choice.get("finish_reason"):
                prefix += self._flush_choice(idx)
            choices.append({**choice, "delta": delta})
        return prefix + serialize(ev.name, {**data, "choices": choices})

    def _tool_delta(self, idx: int, tc: Any) -> Any:
        if not isinstance(tc, dict) or not isinstance(tc.get("function"), dict):
            return tc
        f = dict(tc["function"])
        if isinstance(f.get("name"), str):
            f["name"] = self.t.reverse(f["name"])
        if isinstance(f.get("arguments"), str):
            key = (idx, int(tc.get("index", 0)))
            r = self.args.setdefault(key, JsonStreamReverser(self.t))
            f["arguments"] = r.feed(f["arguments"])
        return {**tc, "function": f}

    def _flush_choice(self, idx: int) -> bytes:
        delta: dict[str, Any] = {}
        for field in TEXT_FIELDS:
            r = self.text.pop((idx, field), None)
            if r is not None:
                tail = r.flush()
                if tail:
                    delta[field] = tail
        calls = []
        for key in sorted(k for k in self.args if k[0] == idx):
            tail = self.args.pop(key).close()
            if tail:
                calls.append({"index": key[1], "function": {"arguments": tail}})
        if calls:
            delta["tool_calls"] = calls
        if not delta:
            return b""
        chunk = {
            **self.template,
            "choices": [{"index": idx, "delta": delta, "finish_reason": None}],
        }
        return serialize(None, chunk)

    def _flush_all(self) -> bytes:
        choices = sorted({k[0] for k in self.text} | {k[0] for k in self.args})
        return b"".join(self._flush_choice(i) for i in choices)
