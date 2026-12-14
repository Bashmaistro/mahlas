"""SQLite vault (ARCHITECTURE §7). Never stores secret values (I8).

M1 simplification: the journal is flushed synchronously after each request,
off the transform path. A dedicated writer task comes with the M2 perf work.
"""

from __future__ import annotations

import secrets
import sqlite3
import time
from pathlib import Path

from mahlas.core.transform import Transformer

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS project (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    project_key BLOB NOT NULL,
    created_at REAL NOT NULL,
    schema_version INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS alias_variant (
    alias TEXT PRIMARY KEY,
    term TEXT NOT NULL,
    base TEXT NOT NULL,
    seq INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS surface (
    original_surface TEXT NOT NULL UNIQUE,
    alias_surface TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS fake (
    kind TEXT NOT NULL,
    original_value TEXT NOT NULL,
    fake_value TEXT NOT NULL UNIQUE,
    UNIQUE (kind, original_value)
);
CREATE TABLE IF NOT EXISTS session (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at REAL NOT NULL
);
"""


class Vault:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(_SCHEMA)
        row = self.db.execute("SELECT project_key FROM project WHERE id = 1").fetchone()
        if row is None:
            key = secrets.token_bytes(32)
            self.db.execute(
                "INSERT INTO project VALUES (1, ?, ?, ?)", (key, time.time(), SCHEMA_VERSION)
            )
            self.db.commit()
        else:
            key = row[0]
        self.project_key: bytes = key

    def __repr__(self) -> str:
        return f"Vault({self.path})"

    def start_session(self) -> int:
        cur = self.db.execute("INSERT INTO session (started_at) VALUES (?)", (time.time(),))
        self.db.commit()
        return int(cur.lastrowid or 0)

    def load_into(self, t: Transformer) -> None:
        for alias, term, base in self.db.execute(
            "SELECT alias, term, base FROM alias_variant ORDER BY term, seq"
        ):
            t.load_variant(term, alias, base)
        for original, alias in self.db.execute(
            "SELECT original_surface, alias_surface FROM surface"
        ):
            t.load_surface(original, alias)
        for kind, original, fake in self.db.execute(
            "SELECT kind, original_value, fake_value FROM fake"
        ):
            t.load_fake(kind, original, fake)

    def flush(self, t: Transformer) -> int:
        entries, t.journal = t.journal, []
        if not entries:
            return 0
        with self.db:
            for e in entries:
                if e[0] == "variant":
                    _, term, alias, base = e
                    seq = self.db.execute(
                        "SELECT COUNT(*) FROM alias_variant WHERE term = ?", (term,)
                    ).fetchone()[0]
                    self.db.execute(
                        "INSERT OR IGNORE INTO alias_variant VALUES (?, ?, ?, ?)",
                        (alias, term, base, seq),
                    )
                elif e[0] == "surface":
                    self.db.execute("INSERT OR IGNORE INTO surface VALUES (?, ?)", (e[1], e[2]))
                else:
                    _, kind, original, fake = e
                    self.db.execute(
                        "INSERT OR IGNORE INTO fake VALUES (?, ?, ?)", (kind, original, fake)
                    )
        return len(entries)

    def close(self) -> None:
        self.db.close()
