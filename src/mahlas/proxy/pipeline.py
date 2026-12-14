"""The seam between the HTTP proxy and the transform engine.

The proxy only moves bytes. A :class:`Pipeline` decides what the egress body is
and how responses are reversed. M0 ships :class:`IdentityPipeline`; M1 plugs in
the pseudonymizing pipeline without touching the HTTP code.
"""

from __future__ import annotations

from typing import Protocol


class StreamReverser(Protocol):
    def feed(self, chunk: bytes) -> bytes:
        """Accept raw SSE bytes from upstream and return bytes safe to emit now."""
        ...

    def close(self) -> bytes:
        """Return whatever is still held back. Called once at end of stream."""
        ...


class RequestContext(Protocol):
    egress: bytes
    """The exact bytes sent upstream."""

    def reverse_body(self, body: bytes, status: int) -> bytes:
        """Reverse a complete (non-streaming) upstream response body."""
        ...

    def stream_reverser(self) -> StreamReverser: ...


class Pipeline(Protocol):
    def prepare(self, route: str, body: bytes) -> RequestContext:
        """Transform a request body. ``route`` is ``messages`` or ``count_tokens``.

        Raises :class:`mahlas.proxy.errors.ProxyError` to refuse the request.
        Must never return untransformed content on failure (fail-closed).
        """
        ...


class _IdentityStream:
    def feed(self, chunk: bytes) -> bytes:
        return chunk

    def close(self) -> bytes:
        return b""


class _IdentityContext:
    def __init__(self, body: bytes) -> None:
        self.egress = body

    def reverse_body(self, body: bytes, status: int) -> bytes:
        return body

    def stream_reverser(self) -> StreamReverser:
        return _IdentityStream()


class IdentityPipeline:
    """M0: forwards everything unchanged."""

    def prepare(self, route: str, body: bytes) -> RequestContext:
        return _IdentityContext(body)
