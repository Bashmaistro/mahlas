"""Payload walkers for the Anthropic Messages API (ARCHITECTURE §5.3, §5.4).

Walkers only decide *which* strings are transformed. The transform itself is a
``str -> str`` function from the core.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from typing import Any

Fn = Callable[[str], str]
JSON = Any

THINKING = frozenset({"thinking", "redacted_thinking"})
# Blocks produced upstream that the API wants back unchanged: thinking (signed) and
# advisor results ("round-trip the result blocks verbatim"). Untouched both ways and
# outside the leak guard: they hold only what upstream itself wrote.
VERBATIM = THINKING | {"advisor_tool_result"}
# Claude Code's own attribution line. Upstream rejects a request whose line was altered.
BILLING_HEADER = re.compile(
    r"x-anthropic-billing-header:"
    r"(?: (?:cc_version|cc_entrypoint|cch|cc_workload)=[A-Za-z0-9._-]{1,40};)+"
)


def is_billing_block(b: object) -> bool:
    if not isinstance(b, dict) or b.get("type") != "text":
        return False
    text = b.get("text")
    return isinstance(text, str) and BILLING_HEADER.fullmatch(text) is not None


MEDIA = frozenset({"image", "document"})
# Opaque fields in block types we do not know: never transformed.
OPAQUE_KEYS = frozenset(
    {
        "type",
        "id",
        "tool_use_id",
        "signature",
        "data",
        "encrypted_content",
        "encrypted_index",
        "media_type",
        "cache_control",
    }
)
# JSON Schema fields that name properties: they must keep matching the keys.
SCHEMA_NAME_KEYS = frozenset({"required", "$ref", "$id", "$schema", "type", "format"})


def deep_all(value: JSON, fn: Fn) -> JSON:
    """Transform every string value; keys stay unchanged (tool inputs)."""
    if isinstance(value, str):
        return fn(value)
    if isinstance(value, list):
        return [deep_all(v, fn) for v in value]
    if isinstance(value, dict):
        return {k: deep_all(v, fn) for k, v in value.items()}
    return value


def deep_safe(value: JSON, fn: Fn) -> JSON:
    """Transform string values except opaque fields (unknown block types)."""
    if isinstance(value, str):
        return fn(value)
    if isinstance(value, list):
        return [deep_safe(v, fn) for v in value]
    if isinstance(value, dict):
        return {
            k: (v if k in OPAQUE_KEYS and not isinstance(v, dict) else deep_safe(v, fn))
            for k, v in value.items()
        }
    return value


def deep_schema(value: JSON, fn: Fn) -> JSON:
    if isinstance(value, str):
        return fn(value)
    if isinstance(value, list):
        return [deep_schema(v, fn) for v in value]
    if isinstance(value, dict):
        # A dict under such a key is a property that happens to be named `type`/`format`/...
        return {
            k: (v if k in SCHEMA_NAME_KEYS and not isinstance(v, dict) else deep_schema(v, fn))
            for k, v in value.items()
        }
    return value


class MediaBlocked(Exception):
    pass


class RequestWalker:
    def __init__(self, fn: Fn, media_policy: str = "warn") -> None:
        self.fn = fn
        self.media_policy = media_policy
        self.media_seen = 0

    def walk(self, body: dict[str, Any]) -> dict[str, Any]:
        out = dict(body)
        if "system" in out:
            system = out["system"]
            out["system"] = (
                [b if is_billing_block(b) else self._block(b) for b in system]
                if isinstance(system, list)
                else self._content(system)
            )
        if isinstance(out.get("messages"), list):
            out["messages"] = [self._message(m) for m in out["messages"]]
        if isinstance(out.get("tools"), list):
            out["tools"] = [self._tool(t) for t in out["tools"]]
        return out

    def _message(self, m: JSON) -> JSON:
        if not isinstance(m, dict):
            return m
        m = dict(m)
        if "content" in m:
            m["content"] = self._content(m["content"])
        return m

    def _content(self, c: JSON) -> JSON:
        if isinstance(c, str):
            return self.fn(c)
        if isinstance(c, list):
            return [self._block(b) for b in c]
        return c

    def _tool(self, t: JSON) -> JSON:
        if not isinstance(t, dict):
            return t
        t = dict(t)
        for k in ("name", "description"):
            if isinstance(t.get(k), str):
                t[k] = self.fn(t[k])
        if "input_schema" in t:
            t["input_schema"] = deep_schema(t["input_schema"], self.fn)
        return t

    def _block(self, b: JSON) -> JSON:
        if not isinstance(b, dict):
            return b
        typ = b.get("type")
        if isinstance(typ, str) and typ in VERBATIM:
            return b  # I5: byte-identical
        b = dict(b)
        if typ in MEDIA:
            src = b.get("source")
            if typ == "document" and isinstance(src, dict) and src.get("type") == "text":
                src = dict(src)
                if isinstance(src.get("data"), str):
                    src["data"] = self.fn(src["data"])
                b["source"] = src
            else:
                self.media_seen += 1
                if self.media_policy == "block":
                    raise MediaBlocked(typ)
            for k in ("title", "context"):
                if isinstance(b.get(k), str):
                    b[k] = self.fn(b[k])
            return b
        if typ == "text":
            if isinstance(b.get("text"), str):
                b["text"] = self.fn(b["text"])
            if "citations" in b:
                b["citations"] = deep_safe(b["citations"], self.fn)
            return b
        if typ in ("tool_use", "server_tool_use"):
            if isinstance(b.get("name"), str):
                b["name"] = self.fn(b["name"])
            if "input" in b:
                b["input"] = deep_all(b["input"], self.fn)
            return b
        if typ == "tool_result":
            if "content" in b:
                b["content"] = self._content(b["content"])
            return b
        return deep_safe(b, self.fn)  # web search results and future block types


def reverse_message(msg: JSON, fn: Fn, *, tools: bool = True) -> JSON:
    """Reverse a complete (non-streaming) response body (ARCHITECTURE §5.4)."""
    if not isinstance(msg, dict):
        return msg
    if msg.get("type") == "error" and isinstance(msg.get("error"), dict):
        err = dict(msg["error"])
        if isinstance(err.get("message"), str):
            err["message"] = fn(err["message"])
        return {**msg, "error": err}
    if msg.get("type") != "message" or not isinstance(msg.get("content"), list):
        return msg
    return {**msg, "content": [reverse_block(b, fn, tools=tools) for b in msg["content"]]}


def reverse_block(b: JSON, fn: Fn, *, tools: bool = True) -> JSON:
    if not isinstance(b, dict):
        return b
    typ = b.get("type")
    if isinstance(typ, str) and typ in VERBATIM:
        return b
    b = dict(b)
    if typ == "text":
        if isinstance(b.get("text"), str):
            b["text"] = fn(b["text"])
        return b
    if typ in ("tool_use", "server_tool_use") and not tools:
        deep_all(b.get("input"), fn)  # only to learn the words Claude wrote (§4.5)
        return b  # shadow workspace: the names already match the files on disk
    if typ in ("tool_use", "server_tool_use"):
        if isinstance(b.get("name"), str):
            b["name"] = fn(b["name"])
        if "input" in b:
            b["input"] = deep_all(b["input"], fn)
        return b
    return deep_safe(b, fn)


def egress_strings(body: JSON) -> Iterator[str]:
    """What the leak guard checks in an Anthropic payload: everything except the
    billing line in ``system``, whose content the pattern above pins down."""
    if isinstance(body, dict) and isinstance(body.get("system"), list):
        system = [b for b in body["system"] if not is_billing_block(b)]
        body = {**body, "system": system}
    yield from _strings(body)


def _strings(body: JSON) -> Iterator[str]:
    """Every string (values and keys) the leak guard must check: all of the payload
    except thinking blocks, which come from upstream byte-identical."""
    if isinstance(body, str):
        yield body
    elif isinstance(body, bool) or body is None:
        return
    elif isinstance(body, int | float):
        yield str(body)
    elif isinstance(body, list):
        for v in body:
            yield from _strings(v)
    elif isinstance(body, dict):
        typ = body.get("type")
        if isinstance(typ, str) and typ in VERBATIM:  # a schema `properties.type` is a dict
            return
        for k, v in body.items():
            yield k
            yield from _strings(v)
