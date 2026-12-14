"""Streaming reverse for Responses API events (``event: response.*``).

Deltas go through holdback reversers so pseudonyms split across events still
reverse exactly; ``*.done`` events and item/response snapshots are reversed
whole. A held-back tail is emitted as one extra ``*.delta`` event before the
matching ``*.done``; every later ``sequence_number`` is shifted so numbering
stays strictly increasing and unique.
"""

from __future__ import annotations

import json
from typing import Any

from mahlas.core.jsonstream import JsonStreamReverser
from mahlas.core.transform import TextReverser, Transformer
from mahlas.proxy.anthropic.sse import Event, SSEParser, serialize
from mahlas.proxy.openai.responses import reverse_response, walk_item
from mahlas.proxy.openai.walk import transform_arguments

# delta event -> (done event, field holding the delta, field holding the full value)
_TEXT_EVENTS = {
    "response.output_text.delta": ("response.output_text.done", "delta", "text"),
    "response.refusal.delta": ("response.refusal.done", "delta", "refusal"),
    "response.custom_tool_call_input.delta": (
        "response.custom_tool_call_input.done",
        "delta",
        "input",
    ),
}
_DONE_TO_DELTA = {done: delta for delta, (done, _, _) in _TEXT_EVENTS.items()}
_ARGS_DELTA = "response.function_call_arguments.delta"
_ARGS_DONE = "response.function_call_arguments.done"
_SNAPSHOTS = frozenset(
    {
        "response.created", "response.in_progress", "response.completed", "response.failed",
        "response.incomplete", "response.queued",
    }
)  # fmt: skip
_KEY_FIELDS = ("item_id", "output_index", "content_index")


def _key(data: dict[str, Any], kind: str) -> tuple[Any, ...]:
    return (kind, data.get("output_index"), data.get("content_index"), data.get("item_id"))


class ResponsesSSEReverser:
    def __init__(self, t: Transformer) -> None:
        self.t = t
        self.parser = SSEParser()
        self.text: dict[tuple[Any, ...], TextReverser] = {}
        self.args: dict[tuple[Any, ...], JsonStreamReverser] = {}
        self.offset = 0  # extra events inserted so far

    def feed(self, chunk: bytes) -> bytes:
        return b"".join(self._event(e) for e in self.parser.feed(chunk))

    def close(self) -> bytes:
        return self.parser.rest()

    # ------------------------------------------------------------------

    def _seq(self, data: dict[str, Any]) -> dict[str, Any]:
        if self.offset and isinstance(data.get("sequence_number"), int):
            return {**data, "sequence_number": data["sequence_number"] + self.offset}
        return data

    def _emit(self, ev: Event, data: dict[str, Any], changed: bool) -> bytes:
        if not changed and not self.offset:
            return ev.raw
        return serialize(ev.name, self._seq(data))

    def _extra(
        self, ev: Event, data: dict[str, Any], delta_type: str, field: str, tail: str
    ) -> bytes:
        """An inserted delta event carrying a held-back tail, numbered before ``data``."""
        extra: dict[str, Any] = {"type": delta_type}
        for k in _KEY_FIELDS:
            if k in data:
                extra[k] = data[k]
        extra[field] = tail
        if delta_type == "response.output_text.delta":
            extra["logprobs"] = []
        if isinstance(data.get("sequence_number"), int):
            extra["sequence_number"] = data["sequence_number"] + self.offset
        self.offset += 1
        return serialize(delta_type if ev.name else None, extra)

    def _event(self, ev: Event) -> bytes:
        try:
            data = json.loads(ev.data)
        except ValueError:
            return ev.raw
        if not isinstance(data, dict):
            return ev.raw
        typ = str(data.get("type", ev.name or ""))
        rev = self.t.reverse

        if typ in _TEXT_EVENTS:
            _, field, _ = _TEXT_EVENTS[typ]
            r = self.text.setdefault(_key(data, typ), self.t.text_reverser())
            return self._emit(ev, {**data, field: r.feed(str(data.get(field, "")))}, True)
        if typ in _DONE_TO_DELTA:
            delta_type = _DONE_TO_DELTA[typ]
            _, field, full = _TEXT_EVENTS[delta_type]
            prefix = b""
            k = _key(data, delta_type)
            held = self.text.pop(k) if k in self.text else None
            if held is not None:
                tail = held.flush()
                if tail:
                    prefix = self._extra(ev, data, delta_type, field, tail)
            out = {**data}
            if isinstance(data.get(full), str):
                out[full] = rev(data[full])
            return prefix + self._emit(ev, out, True)
        if typ == _ARGS_DELTA:
            jr = self.args.setdefault(_key(data, typ), JsonStreamReverser(self.t))
            return self._emit(ev, {**data, "delta": jr.feed(str(data.get("delta", "")))}, True)
        if typ == _ARGS_DONE:
            prefix = b""
            k = _key(data, _ARGS_DELTA)
            held_args = self.args.pop(k) if k in self.args else None
            if held_args is not None:
                tail = held_args.close()
                if tail:
                    prefix = self._extra(ev, data, _ARGS_DELTA, "delta", tail)
            out = {**data}
            if "arguments" in data:
                out["arguments"] = transform_arguments(data["arguments"], rev)
            return prefix + self._emit(ev, out, True)
        if typ in ("response.output_item.added", "response.output_item.done") and "item" in data:
            return self._emit(ev, {**data, "item": walk_item(data["item"], rev)}, True)
        if typ in ("response.content_part.added", "response.content_part.done") and "part" in data:
            part = data["part"]
            if isinstance(part, dict):
                part = {k: (rev(v) if k in ("text", "refusal") and isinstance(v, str) else v)
                        for k, v in part.items()}  # fmt: skip
            return self._emit(ev, {**data, "part": part}, True)
        if typ in _SNAPSHOTS and isinstance(data.get("response"), dict):
            return self._emit(
                ev, {**data, "response": reverse_response(data["response"], rev)}, True
            )
        if typ == "response.output_text.annotation.added" and "annotation" in data:
            from mahlas.proxy.anthropic.walk import deep_safe

            return self._emit(ev, {**data, "annotation": deep_safe(data["annotation"], rev)}, True)
        if typ == "error" and isinstance(data.get("message"), str):
            return self._emit(ev, {**data, "message": rev(data["message"])}, True)
        # Reasoning summaries/text and everything else pass through (renumbered if needed).
        return self._emit(ev, data, False)
