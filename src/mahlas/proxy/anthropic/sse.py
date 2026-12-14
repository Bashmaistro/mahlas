"""Server-sent events: incremental parser and serializer.

Works on bytes so a chunk boundary inside a multi-byte UTF-8 character is
harmless: an event is decoded only once it is complete.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

_SEP = re.compile(rb"\r?\n\r?\n")


@dataclass
class Event:
    raw: bytes
    name: str | None
    data: str

    def json(self) -> Any:
        return json.loads(self.data)


def parse_event(raw: bytes) -> Event:
    name: str | None = None
    data: list[str] = []
    for line in raw.decode("utf-8").splitlines():
        if line.startswith("event:"):
            name = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
    return Event(raw, name, "\n".join(data))


class SSEParser:
    def __init__(self) -> None:
        self._buf = b""

    def feed(self, chunk: bytes) -> list[Event]:
        self._buf += chunk
        events: list[Event] = []
        while True:
            m = _SEP.search(self._buf)
            if not m:
                break
            raw = self._buf[: m.end()]
            self._buf = self._buf[m.end() :]
            events.append(parse_event(raw))
        return events

    def rest(self) -> bytes:
        rest, self._buf = self._buf, b""
        return rest


def serialize(name: str | None, data: Any) -> bytes:
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    head = f"event: {name}\n" if name else ""
    return f"{head}data: {payload}\n\n".encode()
