"""Payload walkers for OpenAI-compatible Chat Completions (ARCHITECTURE §14 M5).

Same rules as the Anthropic walker: only string values change, keys never;
tool-call ``arguments`` is a JSON *string* whose values are transformed as JSON.
Unlike Anthropic thinking blocks, OpenAI-style reasoning (``reasoning_content``,
``reasoning``) carries no signature, so it is transformed (and leak-checked) like
any other text: a client may put real text there.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

from mahlas.proxy.anthropic.walk import Fn, MediaBlocked, deep_all, deep_safe, deep_schema

JSON = Any
TEXT_FIELDS = ("content", "refusal", "reasoning_content", "reasoning")
MEDIA_PARTS = frozenset({"image_url", "input_audio", "file", "image"})
OPAQUE = frozenset({"id", "tool_call_id", "type", "role", "index"})


def transform_arguments(args: JSON, fn: Fn) -> JSON:
    """``arguments`` is JSON text: transform its string values, keep its keys."""
    if not isinstance(args, str):
        return deep_all(args, fn)
    try:
        value = json.loads(args)
    except ValueError:
        return fn(args)  # not JSON (partial or free text): treat as text
    return json.dumps(deep_all(value, fn), ensure_ascii=False)


def _function(f: JSON, fn: Fn) -> JSON:
    if not isinstance(f, dict):
        return f
    f = dict(f)
    if isinstance(f.get("name"), str):
        f["name"] = fn(f["name"])
    if "arguments" in f:
        f["arguments"] = transform_arguments(f["arguments"], fn)
    return f


def _tool_calls(calls: JSON, fn: Fn) -> JSON:
    if not isinstance(calls, list):
        return calls
    out = []
    for c in calls:
        if isinstance(c, dict):
            c = dict(c)
            if "function" in c:
                c["function"] = _function(c["function"], fn)
        out.append(c)
    return out


class ChatRequestWalker:
    def __init__(self, fn: Fn, media_policy: str = "warn") -> None:
        self.fn = fn
        self.media_policy = media_policy
        self.media_seen = 0

    def walk(self, body: dict[str, Any]) -> dict[str, Any]:
        out = dict(body)
        fn = self.fn
        if isinstance(out.get("messages"), list):
            out["messages"] = [self._message(m) for m in out["messages"]]
        if isinstance(out.get("tools"), list):
            out["tools"] = [self._tool(t) for t in out["tools"]]
        if isinstance(out.get("functions"), list):
            out["functions"] = [self._function_def(f) for f in out["functions"]]
        rf = out.get("response_format")
        if isinstance(rf, dict) and isinstance(rf.get("json_schema"), dict):
            js = dict(rf["json_schema"])
            for k in ("name", "description"):
                if isinstance(js.get(k), str):
                    js[k] = fn(js[k])
            if "schema" in js:
                js["schema"] = deep_schema(js["schema"], fn)
            out["response_format"] = {**rf, "json_schema": js}
        tc = out.get("tool_choice")
        if isinstance(tc, dict) and isinstance(tc.get("function"), dict):
            out["tool_choice"] = {**tc, "function": _function(tc["function"], fn)}
        fc = out.get("function_call")
        if isinstance(fc, dict):
            out["function_call"] = _function(fc, fn)
        return out

    def _message(self, m: JSON) -> JSON:
        if not isinstance(m, dict):
            return m
        m = dict(m)
        fn = self.fn
        c = m.get("content")
        if isinstance(c, str):
            m["content"] = fn(c)
        elif isinstance(c, list):
            m["content"] = [self._part(p) for p in c]
        for k in ("name", "refusal", "reasoning_content", "reasoning"):
            if isinstance(m.get(k), str):
                m[k] = fn(m[k])
        if "tool_calls" in m:
            m["tool_calls"] = _tool_calls(m["tool_calls"], fn)
        if "function_call" in m:
            m["function_call"] = _function(m["function_call"], fn)
        return m

    def _part(self, p: JSON) -> JSON:
        if not isinstance(p, dict):
            return p
        typ = p.get("type")
        if typ in MEDIA_PARTS:
            self.media_seen += 1
            if self.media_policy == "block":
                raise MediaBlocked(str(typ))
            return p
        p = dict(p)
        if typ in ("text", "input_text", "refusal"):
            for k in ("text", "refusal"):
                if isinstance(p.get(k), str):
                    p[k] = self.fn(p[k])
            return p
        return {k: (v if k in OPAQUE else deep_safe(v, self.fn)) for k, v in p.items()}

    def _function_def(self, f: JSON) -> JSON:
        if not isinstance(f, dict):
            return f
        f = dict(f)
        for k in ("name", "description"):
            if isinstance(f.get(k), str):
                f[k] = self.fn(f[k])
        if "parameters" in f:
            f["parameters"] = deep_schema(f["parameters"], self.fn)
        return f

    def _tool(self, t: JSON) -> JSON:
        if not isinstance(t, dict):
            return t
        t = dict(t)
        if isinstance(t.get("function"), dict):
            t["function"] = self._function_def(t["function"])
        return t


def reverse_chat(data: JSON, fn: Fn) -> JSON:
    """Reverse a complete (non-streaming) Chat Completions response."""
    if not isinstance(data, dict):
        return data
    if isinstance(data.get("error"), dict):
        err = dict(data["error"])
        if isinstance(err.get("message"), str):
            err["message"] = fn(err["message"])
        return {**data, "error": err}
    if not isinstance(data.get("choices"), list):
        return data
    choices = []
    for c in data["choices"]:
        if isinstance(c, dict) and isinstance(c.get("message"), dict):
            msg = dict(c["message"])
            for k in TEXT_FIELDS:
                if isinstance(msg.get(k), str):
                    msg[k] = fn(msg[k])
            if "tool_calls" in msg:
                msg["tool_calls"] = _tool_calls(msg["tool_calls"], fn)
            if "function_call" in msg:
                msg["function_call"] = _function(msg["function_call"], fn)
            c = {**c, "message": msg}
        choices.append(c)
    return {**data, "choices": choices}


def egress_strings(body: JSON) -> Iterator[str]:
    """Every string and key of the payload."""
    if isinstance(body, str):
        yield body
    elif isinstance(body, bool) or body is None:
        return
    elif isinstance(body, int | float):
        yield str(body)
    elif isinstance(body, list):
        for v in body:
            yield from egress_strings(v)
    elif isinstance(body, dict):
        for k, v in body.items():
            yield k
            yield from egress_strings(v)


def inject_note(body: dict[str, Any], note: str) -> dict[str, Any]:
    """A separate system message first: stable across turns, so prefix caching holds."""
    msgs = body.get("messages")
    if not isinstance(msgs, list):
        return body
    return {**body, "messages": [{"role": "system", "content": note}, *msgs]}
