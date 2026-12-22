"""SQLite vault (ARCHITECTURE §7). Never stores secret values (I8).

M1 simplification: the journal is flushed synchronously after each request,
off the transform path. A dedicated writer task comes with the M2 perf work.
"""

from __future__ import annotations

import secrets
import sqlite3
import threading
import time
from pathlib import Path

from mahlas.core.casing import fold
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
CREATE TABLE IF NOT EXISTS scan_file (
    path TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS scan_file_term (
    path TEXT NOT NULL,
    norm TEXT NOT NULL,
    count INTEGER NOT NULL,
    surface TEXT NOT NULL,
    PRIMARY KEY (path, norm)
);
CREATE INDEX IF NOT EXISTS scan_file_term_norm ON scan_file_term (norm);
CREATE TABLE IF NOT EXISTS scan_file_hint (
    path TEXT NOT NULL,
    kind TEXT NOT NULL,
    value TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS scan_file_hint_path ON scan_file_hint (path);
CREATE TABLE IF NOT EXISTS scan_context (
    norm TEXT NOT NULL,
    path TEXT NOT NULL,
    line INTEGER NOT NULL,
    snippet TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS scan_context_norm ON scan_context (norm);
CREATE TABLE IF NOT EXISTS term (
    norm TEXT PRIMARY KEY,
    surface TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('safe', 'sensitive', 'unknown')),
    category TEXT NOT NULL,
    source TEXT NOT NULL,
    count INTEGER NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS llm_verdict (
    norm TEXT NOT NULL,
    model TEXT NOT NULL,
    sensitive INTEGER NOT NULL,
    category TEXT NOT NULL,
    confidence REAL NOT NULL,
    at REAL NOT NULL,
    PRIMARY KEY (norm, model)
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS learned_safe (
    norm TEXT PRIMARY KEY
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
        # Built on the main thread, then used by the proxy's event-loop thread
        # (`mahlas claude`). Access is serialized by the loop; the lock is a backstop.
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.RLock()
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
        # Words upstream wrote itself. Policy terms loaded later still win: a term in
        # t.terms is matched before the learned set is ever consulted.
        t.learned_safe.update(n for (n,) in self.db.execute("SELECT norm FROM learned_safe"))

    def drop_aliases_except(self, keep: set[str]) -> None:
        """Forget retired aliases and their stored casings."""
        with self.lock, self.db:
            gone = [a for (a,) in self.db.execute("SELECT alias FROM alias_variant")]
            gone = [a for a in gone if a not in keep]
            self.db.executemany("DELETE FROM alias_variant WHERE alias = ?", [(a,) for a in gone])
            bad = set(gone)
            rows = [s for (s,) in self.db.execute("SELECT alias_surface FROM surface")]
            self.db.executemany(
                "DELETE FROM surface WHERE alias_surface = ?",
                [(s,) for s in rows if fold(s) in bad],
            )

    def flush(self, t: Transformer) -> int:
        entries, t.journal = t.journal, []
        if not entries:
            return 0
        with self.lock, self.db:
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
                elif e[0] == "safe":
                    self.db.execute("INSERT OR IGNORE INTO learned_safe VALUES (?)", (e[1],))
                else:
                    _, kind, original, fake = e
                    self.db.execute(
                        "INSERT OR IGNORE INTO fake VALUES (?, ?, ?)", (kind, original, fake)
                    )
        return len(entries)

    # ------------------------------------------------------------ scan results

    def set_meta(self, key: str, value: str) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))

    def meta(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row[0])

    def last_scan_at(self) -> float | None:
        v = self.meta("last_scan_at")
        return None if v is None else float(v)

    def scan_hashes(self) -> dict[str, str]:
        return dict(self.db.execute("SELECT path, sha256 FROM scan_file"))

    def replace_file(
        self,
        path: str,
        sha256: str,
        terms: dict[str, tuple[int, str]],
        contexts: list[tuple[str, int, str]],
        hints: list[tuple[str, str]] | None = None,
    ) -> None:
        """Store one file's candidate terms ``norm -> (count, surface)`` and snippets."""
        self.db.execute("DELETE FROM scan_file_term WHERE path = ?", (path,))
        self.db.execute("DELETE FROM scan_context WHERE path = ?", (path,))
        self.db.execute("DELETE FROM scan_file_hint WHERE path = ?", (path,))
        self.db.execute("INSERT OR REPLACE INTO scan_file VALUES (?, ?)", (path, sha256))
        self.db.executemany(
            "INSERT INTO scan_file_hint VALUES (?, ?, ?)", [(path, k, v) for k, v in hints or []]
        )
        self.db.executemany(
            "INSERT INTO scan_file_term VALUES (?, ?, ?, ?)",
            [(path, n, c, s) for n, (c, s) in terms.items()],
        )
        self.db.executemany(
            "INSERT INTO scan_context VALUES (?, ?, ?, ?)",
            [(n, path, line, snip) for n, line, snip in contexts],
        )

    def forget_files(self, paths: list[str]) -> None:
        for p in paths:
            self.db.execute("DELETE FROM scan_file WHERE path = ?", (p,))
            self.db.execute("DELETE FROM scan_file_term WHERE path = ?", (p,))
            self.db.execute("DELETE FROM scan_context WHERE path = ?", (p,))
            self.db.execute("DELETE FROM scan_file_hint WHERE path = ?", (p,))

    def hints(self) -> list[tuple[str, str]]:
        return list(self.db.execute("SELECT kind, value FROM scan_file_hint"))

    def commit(self) -> None:
        self.db.commit()

    def aggregate_terms(self) -> dict[str, tuple[int, str]]:
        """``norm -> (total count, most frequent surface)`` over all scanned files."""
        totals: dict[str, int] = {}
        best: dict[str, tuple[int, str]] = {}
        for norm, surface, count in self.db.execute(
            "SELECT norm, surface, SUM(count) FROM scan_file_term GROUP BY norm, surface"
        ):
            totals[norm] = totals.get(norm, 0) + count
            if count > best.get(norm, (-1, ""))[0]:
                best[norm] = (count, surface)
        return {n: (totals[n], best[n][1]) for n in totals}

    def contexts(self, norm: str, limit: int = 3) -> list[tuple[str, int, str]]:
        return list(
            self.db.execute(
                "SELECT path, line, snippet FROM scan_context WHERE norm = ? LIMIT ?",
                (norm, limit),
            )
        )

    def set_terms(self, rows: list[tuple[str, str, str, str, str, int]]) -> None:
        """Replace scan decisions: ``(norm, surface, decision, category, source, count)``."""
        now = time.time()
        with self.db:
            self.db.execute("DELETE FROM term")
            self.db.executemany(
                "INSERT INTO term VALUES (?, ?, ?, ?, ?, ?, ?)", [(*r, now) for r in rows]
            )

    def terms(self, decision: str | None = None) -> list[tuple[str, str, str, str, str, int]]:
        q = "SELECT norm, surface, decision, category, source, count FROM term"
        if decision:
            return list(self.db.execute(q + " WHERE decision = ? ORDER BY count DESC", (decision,)))
        return list(self.db.execute(q + " ORDER BY count DESC"))

    def add_decision(
        self, norm: str, surface: str, decision: str, category: str, source: str
    ) -> None:
        """A term found outside the scan. The next scan replaces it."""
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO term VALUES (?, ?, ?, ?, ?, 1, ?)",
                (norm, surface, decision, category, source, time.time()),
            )

    def set_decision(self, norm: str, decision: str, category: str, source: str) -> None:
        with self.db:
            self.db.execute(
                "UPDATE term SET decision = ?, category = ?, source = ?, updated_at = ? "
                "WHERE norm = ?",
                (decision, category, source, time.time(), norm),
            )

    def llm_verdicts(self, model: str) -> dict[str, tuple[bool, str, float]]:
        """Cached classifications: a term is classified once per project and model."""
        return {
            n: (bool(sv), c, conf)
            for n, sv, c, conf in self.db.execute(
                "SELECT norm, sensitive, category, confidence FROM llm_verdict WHERE model = ?",
                (model,),
            )
        }

    def put_llm_verdicts(self, model: str, rows: list[tuple[str, bool, str, float]]) -> None:
        now = time.time()
        with self.db:
            self.db.executemany(
                "INSERT OR REPLACE INTO llm_verdict VALUES (?, ?, ?, ?, ?, ?)",
                [(n, model, int(sv), c, conf, now) for n, sv, c, conf in rows],
            )

    def close(self) -> None:
        self.db.close()
