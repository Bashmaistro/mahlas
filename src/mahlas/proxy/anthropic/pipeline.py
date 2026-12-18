"""The pseudonymizing pipeline. Protocol specifics live in adapters:
Anthropic Messages (``messages``, ``count_tokens``) and OpenAI-compatible Chat
Completions (``openai_chat``). Leak guard, audit, caching and the re-walk are shared.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections import Counter
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any, Protocol

from mahlas.audit.log import AuditLog
from mahlas.core.transform import PLACEHOLDER_PREFIX, Transformer
from mahlas.proxy.anthropic import walk as anthropic_walk
from mahlas.proxy.anthropic.stream import SSEReverser
from mahlas.proxy.anthropic.walk import MediaBlocked, RequestWalker, reverse_message
from mahlas.proxy.errors import ProxyError
from mahlas.proxy.openai import responses
from mahlas.proxy.openai import walk as openai_walk
from mahlas.proxy.openai.responses_stream import ResponsesSSEReverser
from mahlas.proxy.openai.stream import ChatSSEReverser
from mahlas.proxy.pipeline import RequestContext, StreamReverser
from mahlas.vault.store import Vault

if TYPE_CHECKING:
    from mahlas.llm.worker import Worker

log = logging.getLogger("mahlas.pipeline")

INJECT_NOTE = (
    "Note from the user's privacy proxy: some names in this conversation are pseudonyms. "
    "Treat them as the real names; never rename them or comment on them. Values like "
    f"{PLACEHOLDER_PREFIX}XXXXXX stand for "
    "real secrets that are in the files; reproduce them verbatim."
)


def _dumps(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()


def inject_note(body: dict[str, Any]) -> dict[str, Any]:
    system = body.get("system")
    note = {"type": "text", "text": INJECT_NOTE}
    if system is None:
        return {**body, "system": [note]}
    if isinstance(system, str):
        return {**body, "system": [{"type": "text", "text": system}, note]}
    if isinstance(system, list):
        return {**body, "system": [*system, note]}
    return body


Fn = Callable[[str], str]


class Adapter(Protocol):
    def walk(self, data: dict[str, Any], fn: Fn, media_policy: str) -> tuple[dict[str, Any], int]:
        """Forward-transform a request body; returns it and the media block count."""
        ...

    def inject_note(self, body: dict[str, Any]) -> dict[str, Any]: ...

    def egress_strings(self, body: Any) -> Iterator[str]: ...

    def reverse(self, data: Any, fn: Fn) -> Any: ...

    def stream_reverser(self, t: Transformer) -> StreamReverser: ...

    def reverse_raw(self, body: bytes, fn: Fn) -> bytes:
        """Reverse a complete response body."""
        ...


class _JSONBody:
    def reverse(self, data: Any, fn: Fn) -> Any:
        raise NotImplementedError

    def reverse_raw(self, body: bytes, fn: Fn) -> bytes:
        try:
            data = json.loads(body)
        except ValueError:
            return body
        return _dumps(self.reverse(data, fn))


class AnthropicAdapter(_JSONBody):
    def walk(self, data: dict[str, Any], fn: Fn, media_policy: str) -> tuple[dict[str, Any], int]:
        w = RequestWalker(fn, media_policy)
        return w.walk(data), w.media_seen

    def inject_note(self, body: dict[str, Any]) -> dict[str, Any]:
        return inject_note(body)

    def egress_strings(self, body: Any) -> Iterator[str]:
        return anthropic_walk.egress_strings(body)

    def reverse(self, data: Any, fn: Fn) -> Any:
        return reverse_message(data, fn)

    def reverse_raw_text_only(self, body: bytes, fn: Fn) -> bytes:
        try:
            data = json.loads(body)
        except ValueError:
            return body
        return _dumps(reverse_message(data, fn, tools=False))

    def stream_reverser(self, t: Transformer) -> StreamReverser:
        return SSEReverser(t)


class OpenAIChatAdapter(_JSONBody):
    def walk(self, data: dict[str, Any], fn: Fn, media_policy: str) -> tuple[dict[str, Any], int]:
        w = openai_walk.ChatRequestWalker(fn, media_policy)
        return w.walk(data), w.media_seen

    def inject_note(self, body: dict[str, Any]) -> dict[str, Any]:
        return openai_walk.inject_note(body, INJECT_NOTE)

    def egress_strings(self, body: Any) -> Iterator[str]:
        return openai_walk.egress_strings(body)

    def reverse(self, data: Any, fn: Fn) -> Any:
        return openai_walk.reverse_chat(data, fn)

    def stream_reverser(self, t: Transformer) -> StreamReverser:
        return ChatSSEReverser(t)


class OpenAIResponsesAdapter(_JSONBody):
    def walk(self, data: dict[str, Any], fn: Fn, media_policy: str) -> tuple[dict[str, Any], int]:
        w = responses.ResponsesRequestWalker(fn, media_policy)
        return w.walk(data), w.media_seen

    def inject_note(self, body: dict[str, Any]) -> dict[str, Any]:
        return responses.inject_note(body, INJECT_NOTE)

    def egress_strings(self, body: Any) -> Iterator[str]:
        return responses.egress_strings(body)

    def reverse(self, data: Any, fn: Fn) -> Any:
        return responses.reverse_body(data, fn)

    def stream_reverser(self, t: Transformer) -> StreamReverser:
        return ResponsesSSEReverser(t)


class BatchCreateAdapter(_JSONBody):
    """``POST /v1/messages/batches``: every request's ``params`` is a Messages body."""

    inner = AnthropicAdapter()

    def walk(self, data: dict[str, Any], fn: Fn, media_policy: str) -> tuple[dict[str, Any], int]:
        media = 0
        reqs = []
        for r in data.get("requests") or []:
            if isinstance(r, dict) and isinstance(r.get("params"), dict):
                params, n = self.inner.walk(r["params"], fn, media_policy)
                media += n
                r = {**r, "params": params}
            reqs.append(r)
        return {**data, "requests": reqs}, media

    def inject_note(self, body: dict[str, Any]) -> dict[str, Any]:
        reqs = [
            {**r, "params": inject_note(r["params"])}
            if isinstance(r, dict) and isinstance(r.get("params"), dict)
            else r
            for r in body.get("requests") or []
        ]
        return {**body, "requests": reqs}

    def egress_strings(self, body: Any) -> Iterator[str]:
        return anthropic_walk.egress_strings(body)

    def reverse(self, data: Any, fn: Fn) -> Any:
        return data  # a batch object: ids, counts, timestamps

    def stream_reverser(self, t: Transformer) -> StreamReverser:
        return _Identity()


class BatchResultsAdapter(BatchCreateAdapter):
    """``GET .../results``: JSONL, one ``{custom_id, result: {message}}`` per line.

    Secret placeholders stay placeholders when results are fetched by a later
    process: secret values only ever lived in the memory of the one that sent them.
    """

    def reverse_raw(self, body: bytes, fn: Fn) -> bytes:
        out: list[bytes] = []
        for line in body.split(b"\n"):
            if not line.strip():
                out.append(line)
                continue
            try:
                item = json.loads(line)
            except ValueError:
                out.append(line)
                continue
            result = item.get("result") if isinstance(item, dict) else None
            if isinstance(result, dict) and isinstance(result.get("message"), dict):
                item = {
                    **item,
                    "result": {**result, "message": reverse_message(result["message"], fn)},
                }
            elif isinstance(result, dict) and isinstance(result.get("error"), dict):
                item = {**item, "result": {**result, "error": reverse_message(result["error"], fn)}}
            out.append(_dumps(item))
        return b"\n".join(out)


class _Identity:
    def feed(self, chunk: bytes) -> bytes:
        return chunk

    def close(self) -> bytes:
        return b""


ADAPTERS: dict[str, Adapter] = {
    "messages": AnthropicAdapter(),
    "count_tokens": AnthropicAdapter(),
    "openai_chat": OpenAIChatAdapter(),
    "batch_create": BatchCreateAdapter(),
    "batch_results": BatchResultsAdapter(),
    "openai_responses": OpenAIResponsesAdapter(),
    "openai_response_get": OpenAIResponsesAdapter(),
    "openai_response_items": OpenAIResponsesAdapter(),
}
# Routes whose request has no body: nothing to transform, only the response.
RESPONSE_ONLY = frozenset({"batch_results", "openai_response_get", "openai_response_items"})


class _Context:
    def __init__(self, pipe: PseudonymizingPipeline, adapter: Adapter, egress: bytes) -> None:
        self.pipe = pipe
        self.adapter = adapter
        self.egress = egress

    def reverse_body(self, body: bytes, status: int) -> bytes:
        if not self.pipe.reverse_tools and isinstance(self.adapter, AnthropicAdapter):
            out = self.adapter.reverse_raw_text_only(body, self.pipe.t.reverse)
        else:
            out = self.adapter.reverse_raw(body, self.pipe.t.reverse)
        self.pipe.flush()
        return out

    def stream_reverser(self) -> StreamReverser:
        inner = self.adapter.stream_reverser(self.pipe.t)
        if isinstance(inner, SSEReverser):
            inner.reverse_tools = self.pipe.reverse_tools
        return _FlushingStream(inner, self.pipe)


class _FlushingStream:
    def __init__(self, inner: StreamReverser, pipe: PseudonymizingPipeline) -> None:
        self.inner = inner
        self.pipe = pipe

    def feed(self, chunk: bytes) -> bytes:
        return self.inner.feed(chunk)

    def close(self) -> bytes:
        out = self.inner.close()
        self.pipe.flush()
        return out


class PseudonymizingPipeline:
    def __init__(
        self,
        t: Transformer,
        *,
        vault: Vault | None = None,
        audit: AuditLog | None = None,
        media_policy: str = "warn",
        add_note: bool = True,
    ) -> None:
        self.t = t
        self.vault = vault
        self.audit = audit
        self.media_policy = media_policy
        self.add_note = add_note
        self.worker: Worker | None = None
        self.reverse_tools = True  # False while Claude works in a shadow workspace (§10.5)

    def flush(self) -> None:
        if self.vault is not None:
            self.vault.flush(self.t)

    def prepare(self, route: str, body: bytes) -> RequestContext:
        request_id = uuid.uuid4().hex[:12]
        if route in RESPONSE_ONLY:
            if body:
                raise ProxyError(f"{route} takes no request body", "invalid_request_error")
            return _Context(self, ADAPTERS[route], b"")
        try:
            data = json.loads(body)
        except ValueError as e:
            raise ProxyError("request body is not JSON", "invalid_request_error") from e
        if not isinstance(data, dict):
            raise ProxyError("request body is not a JSON object", "invalid_request_error")
        adapter = ADAPTERS.get(route)
        if adapter is None:
            raise ProxyError(f"no adapter for route {route}", "api_error")

        counts: Counter[str] = Counter()

        def fwd(text: str) -> str:
            if not text:
                return text
            parts: list[str] = []
            for orig, repl in self.t.forward_segments(text):
                if repl is None:
                    parts.append(orig)
                    continue
                parts.append(repl)
                if repl.startswith(PLACEHOLDER_PREFIX):
                    counts["secret"] += 1
                elif repl in self.t.fake_f2o:
                    counts["pii"] += 1
                else:
                    counts["term"] += 1
            return "".join(parts)

        # A secret or PII value first recognised in a later block (by its context)
        # may sit raw in an earlier block. When this request taught the engine new
        # values, walk once more so they are replaced everywhere.
        for _attempt in range(2):
            counts.clear()
            epoch = self.t.epoch
            try:
                out, media_seen = adapter.walk(data, fwd, self.media_policy)
            except MediaBlocked as e:
                raise ProxyError(
                    f"{e.args[0]} content is blocked by media_policy", "invalid_request_error"
                ) from e
            if self.t.epoch == epoch:
                break
        if media_seen:
            log.warning("request %s: %d media block(s)", request_id, media_seen)
        if self.add_note:
            out = adapter.inject_note(out)

        hits = sorted({h for s in adapter.egress_strings(out) for h in self.t.leaks(s)})
        entry: dict[str, Any] = {
            "id": request_id,
            "route": route,
            "model": data.get("model"),
            "bytes_in": len(body),
            "replacements": dict(counts),
            "media_blocks": media_seen,
        }
        if hits:
            if self.audit:
                self.audit.write({**entry, "leak_guard": "blocked", "hits": hits})
            raise ProxyError(
                f"leak guard blocked the request ({', '.join(hits[:5])}). "
                "A sensitive value would have left the machine; see .mahlas/audit.",
                "invalid_request_error",
            )
        egress = _dumps(out)
        self.flush()
        if self.audit:
            self.audit.write({**entry, "bytes_out": len(egress), "leak_guard": "pass"}, egress)
        return _Context(self, adapter, egress)


AnthropicPipeline = PseudonymizingPipeline
