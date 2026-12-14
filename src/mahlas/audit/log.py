"""Audit log: ``.mahlas/audit/YYYY-MM-DD.jsonl`` (ARCHITECTURE §12).

One line per request: counts only. With ``payloads=True`` the pseudonymized
egress (what actually left the machine) is stored too. Never originals.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any


class AuditLog:
    def __init__(self, directory: Path, *, enabled: bool = True, payloads: bool = False) -> None:
        self.directory = directory
        self.enabled = enabled
        self.payloads = payloads

    def write(self, entry: dict[str, Any], egress: bytes | None = None) -> None:
        if not self.enabled:
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        record = {"time": time.time(), **entry}
        if self.payloads and egress is not None:
            record["egress"] = egress.decode("utf-8", "replace")
        path = self.directory / time.strftime("%Y-%m-%d.jsonl")
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
