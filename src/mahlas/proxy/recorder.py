"""Fixture recorder for M0 (``mahlas serve --record``).

Writes one JSON file per exchange. Auth headers are redacted. The bodies are
stored as-is, so only record sessions on synthetic repositories.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_REDACT = frozenset({"x-api-key", "authorization", "cookie"})


def redact_headers(headers: list[tuple[str, str]] | dict[str, str]) -> dict[str, str]:
    items = headers.items() if isinstance(headers, dict) else headers
    out: dict[str, str] = {}
    for k, v in items:
        out[k.lower()] = "<redacted>" if k.lower() in _REDACT else v
    return out


@dataclass
class Exchange:
    method: str
    path: str
    request_headers: dict[str, str]
    request_body: bytes
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    started_at: float = field(default_factory=time.time)
    status: int | None = None
    response_headers: dict[str, str] = field(default_factory=dict)
    response_body: bytearray = field(default_factory=bytearray)
    egress_body: bytes | None = None

    def to_json(self) -> dict[str, Any]:
        def body(b: bytes) -> Any:
            try:
                return json.loads(b) if b else None
            except ValueError:
                return b.decode("utf-8", "replace")

        streamed = self.response_headers.get("content-type", "").startswith("text/event-stream")
        data: dict[str, Any] = {
            "id": self.id,
            "started_at": self.started_at,
            "method": self.method,
            "path": self.path,
            "request_headers": self.request_headers,
            "request_body": body(self.request_body),
            "status": self.status,
            "response_headers": self.response_headers,
        }
        if self.egress_body is not None and self.egress_body != self.request_body:
            data["egress_body"] = body(self.egress_body)
        if streamed:
            data["response_sse"] = self.response_body.decode("utf-8", "replace")
        else:
            data["response_body"] = body(bytes(self.response_body))
        return data


class Recorder:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)

    def save(self, ex: Exchange) -> Path:
        stamp = time.strftime("%Y%m%dT%H%M%S", time.localtime(ex.started_at))
        path = self.directory / f"{stamp}_{ex.id}.json"
        path.write_text(json.dumps(ex.to_json(), indent=2, ensure_ascii=False), encoding="utf-8")
        return path
