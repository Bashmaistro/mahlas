"""``mahlas scan``: discover candidate terms in a repository (ARCHITECTURE §8).

Per file (skipped when its content hash is unchanged):
- every sub-word that is not an ordinary word is counted, with one masked snippet;
- namespace / package declarations and manifest names are kept as hints.

Then all files are aggregated and each candidate is classified:
SENSITIVE (person names, the repo's own names, git identities), SAFE (dependency
names) or UNKNOWN (the rest: pseudonymized in strict mode until reviewed).
"""

from __future__ import annotations

import hashlib
import os
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from mahlas.core.casing import fold
from mahlas.core.detectors.secrets import detect_secrets
from mahlas.core.split import is_hex_literal, iter_subwords, subwords
from mahlas.discovery import manifests
from mahlas.discovery.gitmeta import IdentityHints, git_files, identity_hints
from mahlas.discovery.vocabulary import Vocabulary
from mahlas.vault.store import Vault
from mahlas.vault.termsfile import PUBLIC_SUFFIX_LABELS, TermsFile

MAX_FILE_BYTES = 2_000_000
SNIPPET_CHARS = 200
# Embedded data (an image inlined as base64), not words: no name is this long without a break.
# The request path does not use this, it still looks at every character.
DATA_BLOB = re.compile(r"[A-Za-z0-9+/=]{300,}")
BINARY_EXT = frozenset(
    ".png .jpg .jpeg .gif .bmp .ico .webp .pdf .zip .gz .tgz .bz2 .xz .7z .rar .jar .war "
    ".class .dll .exe .so .dylib .o .a .pyc .woff .woff2 .ttf .otf .eot .mp3 .mp4 .mov "
    ".avi .wav .sqlite .db .bin .pack .idx .lock".split()
)
# Public package names and checksums; `*.lock` is covered above.
LOCK_FILES = frozenset(
    {"package-lock.json", "npm-shrinkwrap.json", "packages.lock.json", "pnpm-lock.yaml"}
)
NAMESPACE_STOP = frozenset(
    {"com", "org", "net", "io", "main", "app", "src", "lib", "test", "tests"}
)
PERSON_SOURCES = ("git",)


@dataclass
class Decision:
    norm: str
    surface: str
    decision: str
    category: str
    source: str
    count: int


@dataclass
class ScanReport:
    files_seen: int = 0
    files_scanned: int = 0
    files_unchanged: int = 0
    files_skipped: int = 0
    files_removed: int = 0
    seconds: float = 0.0
    decisions: list[Decision] = field(default_factory=list)
    is_git: bool = False
    paths: list[str] = field(default_factory=list)

    def by(self, decision: str) -> list[Decision]:
        return [d for d in self.decisions if d.decision == decision]


def walk(root: Path, exclude: Iterable[str], changed_only: bool) -> tuple[list[str], bool]:
    """Relative paths to scan, and whether the list is complete (not ``--changed``)."""
    excl = set(exclude) | {".git", ".mahlas"}
    files = git_files(root, changed_only)
    if files is not None:
        return [f for f in files if not excl & set(Path(f).parts)], not changed_only
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in excl and not d.startswith(".")]
        for name in filenames:
            out.append(str((Path(dirpath) / name).relative_to(root)))
    return sorted(out), True


def _snippet(line: str, start: int) -> str:
    masked = line
    for d in sorted(detect_secrets(line), key=lambda d: -d.start):
        masked = masked[: d.start] + "****" + masked[d.end :]
    lo = max(0, min(start, len(masked)) - SNIPPET_CHARS // 2)
    return masked[lo : lo + SNIPPET_CHARS].strip()


class Scanner:
    def __init__(self, root: Path, vault: Vault, vocab: Vocabulary, *, min_term_len: int = 3,
                 exclude: Iterable[str] = (), user: TermsFile | None = None,
                 review_below_zipf: float = 4.0) -> None:  # fmt: skip
        self.root = root
        self.vault = vault
        self.vocab = vocab
        self.min_term_len = min_term_len
        self.exclude = list(exclude)
        self.user = user or TermsFile()
        self.review_below_zipf = review_below_zipf
        self._candidate: dict[str, bool] = {}

    def is_candidate(self, norm: str) -> bool:
        c = self._candidate.get(norm)
        if c is None:
            c = (
                len(norm) >= self.min_term_len
                and not norm.isdigit()
                and (
                    not self.vocab.is_safe(norm) or self.vocab.is_weak(norm, self.review_below_zipf)
                )
            )
            self._candidate[norm] = c
        return c

    def scan_text(
        self, path: str, text: str
    ) -> tuple[dict[str, tuple[int, str]], list[tuple[str, int, str]], list[tuple[str, str]]]:
        counts: dict[str, int] = {}
        surfaces: dict[str, dict[str, int]] = {}
        contexts: dict[str, tuple[int, str]] = {}
        for line_no, raw in enumerate(text.splitlines(), 1):
            line = DATA_BLOB.sub(" ", raw)
            for s, e in iter_subwords(line):
                if is_hex_literal(line, s, e):
                    continue
                surface = line[s:e]
                norm = fold(surface)
                if not self.is_candidate(norm):
                    continue
                counts[norm] = counts.get(norm, 0) + 1
                per = surfaces.setdefault(norm, {})
                per[surface] = per.get(surface, 0) + 1
                if norm not in contexts:
                    contexts[norm] = (line_no, _snippet(line, s))
        terms = {n: (c, max(surfaces[n], key=lambda k: surfaces[n][k])) for n, c in counts.items()}
        ctx = [(n, ln, snip) for n, (ln, snip) in contexts.items()]
        hints = [("namespace", m.group(1)) for m in manifests.NAMESPACE_DECL.finditer(text)]
        if manifests.is_manifest(path):
            info = manifests.parse(path, text)
            hints += [("own", v) for v in sorted(info.own)] + [
                ("dep", v) for v in sorted(info.deps)
            ]
        return terms, ctx, hints

    def texts(self, paths: Iterable[str]) -> Iterable[tuple[str, str]]:
        for rel in paths:
            full = self.root / rel
            if full.suffix.lower() in BINARY_EXT | {".svg"} or full.name.lower() in LOCK_FILES:
                continue
            try:
                yield rel, full.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue

    def run(self, changed_only: bool = False) -> ScanReport:
        t0 = time.monotonic()
        started_at = time.time()
        report = ScanReport()
        paths, complete = walk(self.root, self.exclude, changed_only)
        report.paths = paths
        known = self.vault.scan_hashes()
        seen: set[str] = set()
        for rel in paths:
            report.files_seen += 1
            full = self.root / rel
            skip = full.suffix.lower() in BINARY_EXT or full.name.lower() in LOCK_FILES
            if skip or not full.is_file():
                report.files_skipped += 1
                continue
            try:
                data = full.read_bytes()
            except OSError:
                report.files_skipped += 1
                continue
            if len(data) > MAX_FILE_BYTES or b"\0" in data[:8192]:
                report.files_skipped += 1
                continue
            seen.add(rel)
            digest = hashlib.sha256(data).hexdigest()
            if known.get(rel) == digest:
                report.files_unchanged += 1
                continue
            terms, ctx, hints = self.scan_text(rel, data.decode("utf-8", "replace"))
            self.vault.replace_file(rel, digest, terms, ctx, hints)
            report.files_scanned += 1
        if complete:
            gone = sorted(set(known) - seen)
            self.vault.forget_files(gone)
            report.files_removed = len(gone)
        self.vault.commit()

        ids = identity_hints(self.root)
        report.is_git = ids.is_git
        report.decisions = self.classify(ids)
        self.vault.set_terms(
            [
                (d.norm, d.surface, d.decision, d.category, d.source, d.count)
                for d in report.decisions
            ]
        )
        self.vault.set_meta("last_scan_at", str(started_at))
        report.seconds = time.monotonic() - t0
        return report

    # ------------------------------------------------------------ classification

    def _subs(self, names: Iterable[str]) -> set[str]:
        out: set[str] = set()
        for name in names:
            for sub in subwords(name.replace("\\", ".")):
                norm = fold(sub)
                if len(norm) >= self.min_term_len and not norm.isdigit():
                    out.add(norm)
        return out

    def sensitive_hints(self, ids: IdentityHints) -> dict[str, tuple[str, str]]:
        """``norm -> (category, source)`` from the repo's own names and identities."""
        hints = self.vault.hints()
        own = {v for k, v in hints if k == "own"} | ids.own
        namespaces = {v for k, v in hints if k == "namespace"}
        ns_parts = {
            seg
            for ns in namespaces
            for seg in ns.replace("\\", ".").split(".")
            if seg.lower() not in NAMESPACE_STOP
        }
        # `ReactNative` in a manifest of the project is the public package `react-native`.
        public = {
            fold(re.sub(r"[^\w]|_", "", v.rsplit("/", 1)[-1])) for k, v in hints if k == "dep"
        }
        out: dict[str, tuple[str, str]] = {}
        for norm in self._subs(own | ns_parts) - public:
            if not self.vocab.is_safe(norm):
                out[norm] = ("product", "manifest")
        for norm in self._subs(
            label
            for org in ids.orgs
            for label in org.split(".")
            if label not in PUBLIC_SUFFIX_LABELS
        ):
            if not self.vocab.is_safe(norm):
                out[norm] = ("org", "git")
        for norm in self._subs(ids.persons):
            if not self.vocab.is_safe(norm):
                out[norm] = ("person", "git")
        return out

    def classify(self, ids: IdentityHints) -> list[Decision]:
        sens = self.sensitive_hints(ids)
        deps = {v for k, v in self.vault.hints() if k == "dep"}
        dep_safe = self._subs(deps) - set(sens)
        agg = self.vault.aggregate_terms()
        user_sens = {fold(t.term): t.category for t in self.user.expanded()}
        user_safe = {fold(t) for t in self.user.safe}
        out: list[Decision] = []
        for norm, (count, surface) in agg.items():
            if norm in user_sens:
                out.append(Decision(norm, surface, "sensitive", user_sens[norm], "user", count))
            elif norm in user_safe:
                out.append(Decision(norm, surface, "safe", "generic", "user", count))
            elif norm in sens:
                cat, src = sens[norm]
                out.append(Decision(norm, surface, "sensitive", cat, src, count))
            elif self.vocab.is_name(norm):
                out.append(Decision(norm, surface, "sensitive", "person", "gazetteer", count))
            elif norm in dep_safe:
                out.append(Decision(norm, surface, "safe", "public_lib", "manifest", count))
            elif self.vocab.is_safe(norm):
                # A rare or suffix-derived word: SAFE, but a local model may upgrade it.
                out.append(Decision(norm, surface, "safe", "generic", "vocab-weak", count))
            else:
                out.append(Decision(norm, surface, "unknown", "other", "scan", count))
        # Identities that never appear in files still protect paths and prompts.
        for norm, (cat, src) in sens.items():
            if norm not in agg and norm not in user_safe:
                out.append(Decision(norm, norm, "sensitive", cat, src, 0))
        out.sort(key=lambda d: (-d.count, d.norm))
        return out
