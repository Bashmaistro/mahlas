"""Upstream HTTP client and header forwarding (ARCHITECTURE §5.2)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

import httpx

# RFC 9110 §7.6.1 hop-by-hop headers, plus headers we always recompute.
HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
)
_DROP_REQUEST = HOP_BY_HOP | {"host", "content-length", "accept-encoding"}
# httpx decompresses for us; the client is served uncompressed.
_DROP_RESPONSE = HOP_BY_HOP | {"content-length", "content-encoding"}


def request_headers(headers: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
    """Headers to send upstream. Auth and anthropic-* headers pass untouched."""
    return [(k, v) for k, v in headers if k.lower() not in _DROP_REQUEST]


def response_headers(headers: Mapping[str, str] | httpx.Headers) -> dict[str, str]:
    return {k: v for k, v in headers.items() if k.lower() not in _DROP_RESPONSE}


def make_client(base_url: str) -> httpx.AsyncClient:
    # No read timeout: streams can idle for a long time between events.
    timeout = httpx.Timeout(connect=10.0, read=None, write=60.0, pool=10.0)
    return httpx.AsyncClient(base_url=base_url, http2=True, timeout=timeout)
