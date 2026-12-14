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
    def __init__(self, directory: Path, *, enabled: bool = True, payloads: bool = False,
                 keep_last: int = 20) -> None:  # fmt: skip
        self.directory = directory
        self.enabled = enabled
        self.payloads = payloads
        self.keep_last = keep_last

    @property
    def egress_dir(self) -> Path:
        return self.directory / "egress"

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
        if egress is not None and self.keep_last > 0:
            self._keep(str(entry.get("id")), record, egress)

    def _keep(self, request_id: str, record: dict[str, Any], egress: bytes) -> None:
        """Ring of the last N egress payloads for `mahlas inspect` (what left the machine:
        pseudonymized, secrets as placeholders)."""
        d = self.egress_dir
        d.mkdir(parents=True, exist_ok=True)
        meta = {k: v for k, v in record.items() if k != "egress"}
        (d / f"{record['time']:.6f}_{request_id}.json").write_bytes(
            json.dumps({"meta": meta}, ensure_ascii=False).encode()[:-1]
            + b', "egress": '
            + egress
            + b"}"
        )
        files = sorted(d.glob("*.json"))
        for old in files[: max(0, len(files) - self.keep_last)]:
            old.unlink(missing_ok=True)

    def kept(self) -> list[Path]:
        return sorted(self.egress_dir.glob("*.json")) if self.egress_dir.exists() else []
