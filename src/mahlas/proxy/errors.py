"""Anthropic-shaped error responses (ARCHITECTURE §5.5)."""

from __future__ import annotations

from starlette.responses import JSONResponse

_STATUS = {
    "invalid_request_error": 400,
    "not_found_error": 404,
    "api_error": 500,
}


class ProxyError(Exception):
    """An error that must reach the client in Anthropic's error shape.

    The message must never contain an original sensitive value.
    """

    def __init__(self, message: str, error_type: str = "api_error") -> None:
        super().__init__(message)
        self.message = message
        self.error_type = error_type


def error_response(message: str, error_type: str = "api_error") -> JSONResponse:
    return JSONResponse(
        {"type": "error", "error": {"type": error_type, "message": f"mahlas: {message}"}},
        status_code=_STATUS.get(error_type, 500),
    )


def sse_error_event(message: str, error_type: str = "api_error") -> bytes:
    """An SSE ``error`` event, for failures after a stream has started."""
    import json

    payload = {"type": "error", "error": {"type": error_type, "message": f"mahlas: {message}"}}
    return f"event: error\ndata: {json.dumps(payload)}\n\n".encode()
