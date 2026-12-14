"""OpenAI Responses API (``/v1/responses``): walkers for requests, responses and items.

Input and output are lists of typed *items*. The same item walker runs in both
directions (``fn`` is forward or reverse):

- ``message``: string or parts (``input_text``, ``output_text``, ``refusal``; media
  parts follow ``media_policy`` on the way out)
- ``function_call``: ``name`` and ``arguments`` (a JSON string: values change, keys never)
- ``custom_tool_call``: ``name`` and free-form ``input`` (Codex's ``apply_patch``)
- ``local_shell_call``: the ``action`` (command, working directory, env)
- ``*_output``: the tool result, text or parts
- ``reasoning``: **untouched** both ways, like Anthropic thinking blocks: it travels
  with ``encrypted_content`` that the server checks, and holds only pseudonyms.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

from mahlas.proxy.anthropic.walk import Fn, MediaBlocked, deep_all, deep_safe, deep_schema
from mahlas.proxy.openai.walk import transform_arguments

JSON = Any
MEDIA_PARTS = frozenset(
    {"input_image", "input_file", "input_audio", "image", "computer_screenshot"}
)
TEXT_PARTS = frozenset({"input_text", "output_text", "text", "summary_text"})
OPAQUE = frozenset(
    {"id", "call_id", "type", "role", "status", "item_id", "file_id", "encrypted_content"}
)


class _Media:
    def __init__(self, policy: str | None) -> None:
        self.policy = policy  # None: reverse direction, media is not counted
        self.seen = 0

    def __call__(self, kind: str) -> None:
        if self.policy is None:
            return
        self.seen += 1
        if self.policy == "block":
            raise MediaBlocked(kind)


def _part(p: JSON, fn: Fn, media: Callable[[str], None]) -> JSON:
    if isinstance(p, str):
        return fn(p)
    if not isinstance(p, dict):
        return p
    typ = p.get("type")
    if typ in MEDIA_PARTS:
        media(str(typ))
        return p
    p = dict(p)
    if typ in TEXT_PARTS or typ == "refusal":
        for k in ("text", "refusal"):
            if isinstance(p.get(k), str):
                p[k] = fn(p[k])
        if "annotations" in p:
            p["annotations"] = deep_safe(p["annotations"], fn)
        return p
    return {k: (v if k in OPAQUE else deep_safe(v, fn)) for k, v in p.items()}


def _content(c: JSON, fn: Fn, media: Callable[[str], None]) -> JSON:
    if isinstance(c, str):
        return fn(c)
    if isinstance(c, list):
        return [_part(p, fn, media) for p in c]
    return c


def walk_item(item: JSON, fn: Fn, media: Callable[[str], None] = lambda _k: None) -> JSON:
    if not isinstance(item, dict):
        return item
    typ = item.get("type") or ("message" if "role" in item else None)
    if typ in ("reasoning", "item_reference"):
        return item
    item = dict(item)
    if typ == "message":
        if "content" in item:
            item["content"] = _content(item["content"], fn, media)
        return item
    if typ == "function_call":
        if isinstance(item.get("name"), str):
            item["name"] = fn(item["name"])
        if "arguments" in item:
            item["arguments"] = transform_arguments(item["arguments"], fn)
        return item
    if typ == "custom_tool_call":
        for k in ("name", "input"):
            if isinstance(item.get(k), str):
                item[k] = fn(item[k])
        return item
    if typ == "local_shell_call":
        if "action" in item:
            item["action"] = {
                k: (v if k == "type" else deep_all(v, fn)) for k, v in dict(item["action"]).items()
            }
        return item
    if isinstance(typ, str) and typ.endswith("_output"):
        if "output" in item:
            item["output"] = _content(item["output"], fn, media)
        return item
    return {k: (v if k in OPAQUE else deep_safe(v, fn)) for k, v in item.items()}


def _tools(tools: JSON, fn: Fn) -> JSON:
    if not isinstance(tools, list):
        return tools
    out = []
    for t in tools:
        if isinstance(t, dict):
            t = dict(t)
            for k in ("name", "description"):
                if isinstance(t.get(k), str):
                    t[k] = fn(t[k])
            if "parameters" in t:
                t["parameters"] = deep_schema(t["parameters"], fn)
            if isinstance(t.get("format"), dict):  # custom tool grammars
                t["format"] = deep_safe(t["format"], fn)
        out.append(t)
    return out


def _common(body: dict[str, Any], fn: Fn) -> dict[str, Any]:
    """Fields shared by requests and (echoed in) response objects."""
    out = dict(body)
    if isinstance(out.get("instructions"), str):
        out["instructions"] = fn(out["instructions"])
    elif isinstance(out.get("instructions"), list):
        out["instructions"] = [walk_item(i, fn) for i in out["instructions"]]
    if "tools" in out:
        out["tools"] = _tools(out["tools"], fn)
    tc = out.get("tool_choice")
    if isinstance(tc, dict) and isinstance(tc.get("name"), str):
        out["tool_choice"] = {**tc, "name": fn(tc["name"])}
    text = out.get("text")
    if isinstance(text, dict) and isinstance(text.get("format"), dict):
        f = dict(text["format"])
        for k in ("name", "description"):
            if isinstance(f.get(k), str):
                f[k] = fn(f[k])
        if "schema" in f:
            f["schema"] = deep_schema(f["schema"], fn)
        out["text"] = {**text, "format": f}
    return out


class ResponsesRequestWalker:
    def __init__(self, fn: Fn, media_policy: str = "warn") -> None:
        self.fn = fn
        self._media = _Media(media_policy)

    @property
    def media_seen(self) -> int:
        return self._media.seen

    def walk(self, body: dict[str, Any]) -> dict[str, Any]:
        out = _common(body, self.fn)
        inp = out.get("input")
        if isinstance(inp, str):
            out["input"] = self.fn(inp)
        elif isinstance(inp, list):
            out["input"] = [walk_item(i, self.fn, self._media) for i in inp]
        prompt = out.get("prompt")
        if isinstance(prompt, dict) and isinstance(prompt.get("variables"), dict):
            out["prompt"] = {
                **prompt,
                "variables": {
                    k: walk_item(v, self.fn, self._media)
                    if isinstance(v, dict)
                    else deep_all(v, self.fn)
                    for k, v in prompt["variables"].items()
                },
            }
        return out


def reverse_response(resp: JSON, fn: Fn) -> JSON:
    """Reverse a response object (also the ones inside ``response.*`` stream events)."""
    if not isinstance(resp, dict):
        return resp
    out = _common(resp, fn)
    if isinstance(out.get("output"), list):
        out["output"] = [walk_item(i, fn) for i in out["output"]]
    if isinstance(out.get("output_text"), str):
        out["output_text"] = fn(out["output_text"])
    err = out.get("error")
    if isinstance(err, dict) and isinstance(err.get("message"), str):
        out["error"] = {**err, "message": fn(err["message"])}
    return out


def reverse_body(data: JSON, fn: Fn) -> JSON:
    """Any Responses body: a response, an item list (``input_items``) or an error."""
    if (
        isinstance(data, dict)
        and data.get("object") == "list"
        and isinstance(data.get("data"), list)
    ):
        return {**data, "data": [walk_item(i, fn) for i in data["data"]]}
    return reverse_response(data, fn)


def egress_strings(body: JSON) -> Iterator[str]:
    """Strings and keys the leak guard checks; reasoning items are skipped (they come
    from upstream unchanged, like thinking blocks)."""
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
        if body.get("type") == "reasoning":
            return
        for k, v in body.items():
            if k == "encrypted_content":
                continue
            yield k
            yield from egress_strings(v)


def inject_note(body: dict[str, Any], note: str) -> dict[str, Any]:
    """Appended to ``instructions``: stable across turns (instructions are resent each turn)."""
    ins = body.get("instructions")
    if isinstance(ins, str) and ins:
        return {**body, "instructions": f"{ins}\n\n{note}"}
    if ins is None or ins == "":
        return {**body, "instructions": note}
    return body
