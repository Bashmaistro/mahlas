"""Pluggable local-model backends (ARCHITECTURE §9.1).

Never in the request path (D1). The locality guard refuses a classifier that is
not on this machine or a private network: sending repo contexts to a remote
model would defeat the purpose.
"""

from __future__ import annotations

import ipaddress
import json
import re
import socket
from typing import Any, Protocol
from urllib.parse import urlparse

Msg = dict[str, str]


class LLMError(Exception):
    pass


class LLMBackend(Protocol):
    name: str
    model: str

    async def complete_json(
        self, messages: list[Msg], schema: dict[str, Any], *, max_tokens: int
    ) -> Any:
        """Return parsed JSON (not yet validated against ``schema``)."""
        ...

    async def aclose(self) -> None: ...


def _is_private(addr: str) -> bool:
    ip = ipaddress.ip_address(addr)
    return ip.is_loopback or ip.is_private or ip.is_link_local


def check_local(base_url: str, allow_remote: bool = False) -> None:
    """Raise :class:`LLMError` unless every address of the host is loopback/private."""
    if allow_remote:
        return
    host = urlparse(base_url).hostname
    if not host:
        raise LLMError(f"invalid LLM base_url: {base_url!r}")
    try:
        addrs = {info[4][0] for info in socket.getaddrinfo(host, None)}
    except OSError as e:
        raise LLMError(f"cannot resolve LLM host {host!r}") from e
    bad = sorted(a for a in addrs if not _is_private(str(a)))
    if bad:
        raise LLMError(
            f"LLM host {host!r} resolves to a public address ({bad[0]}). A remote classifier "
            "would send repository contexts off the machine; set allow_remote = true "
            "(--allow-remote-llm) only if you really mean it."
        )


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)
_TRAILING_COMMA = re.compile(r",(\s*[}\]])")


def repair_json(text: str) -> Any:
    """Parse model output that is *almost* JSON: code fences, prose around it,
    trailing commas. Raises :class:`LLMError` when nothing parses."""
    t = _FENCE.sub("", text.strip())
    try:
        return json.loads(t)
    except ValueError:
        pass
    start = min((i for i in (t.find("{"), t.find("[")) if i >= 0), default=-1)
    if start < 0:
        raise LLMError("model output has no JSON")
    closer = "}" if t[start] == "{" else "]"
    end = t.rfind(closer)
    candidate = _TRAILING_COMMA.sub(r"\1", t[start : end + 1])
    try:
        return json.loads(candidate)
    except ValueError as e:
        raise LLMError(f"unparseable model output: {e}") from e


def make_backend(
    backend: str,
    base_url: str,
    model: str,
    *,
    allow_remote: bool = False,
    api_key: str | None = None,
    timeout: float = 300.0,
) -> LLMBackend:
    if backend == "null":
        from mahlas.llm.null import NullBackend

        return NullBackend()
    if not model:
        raise LLMError("no LLM model configured ([llm] model or --model)")
    check_local(base_url, allow_remote)
    if backend == "ollama":
        from mahlas.llm.ollama import OllamaBackend

        return OllamaBackend(base_url, model, timeout=timeout)
    if backend == "openai_compat":
        from mahlas.llm.openai_compat import OpenAICompatBackend

        return OpenAICompatBackend(base_url, model, api_key=api_key, timeout=timeout)
    raise LLMError(f"unknown LLM backend {backend!r}")
