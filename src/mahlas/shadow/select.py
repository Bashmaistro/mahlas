"""Pick the files a task needs, with the local model (ARCHITECTURE §9, §10.5).

It runs before the request path starts, never inside it.

The prompt holds original names and stays on this machine. No usable answer means the task does
not start: there is no keyword fallback and nothing is sent instead.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mahlas.core.split import subwords
from mahlas.discovery.scanner import BINARY_EXT, LOCK_FILES
from mahlas.llm.backend import LLMBackend

SYMBOL = re.compile(
    r"^\s*(?:export\s+)?(?:async\s+)?(?:def|class|function|fn|func|interface|struct|enum|const|let|var|type)\s+([A-Za-z_]\w*)",
    re.M,
)
MAX_TOKENS = 2000
MAX_CANDIDATES = 40
MAX_TEXT = 300_000
SEARCH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "searches": {
            "type": "array",
            "items": {"type": "string", "maxLength": 40},
            "minItems": 4,
            "maxItems": 14,
        }
    },
    "required": ["searches"],
}
PLAN = (
    "You are about to do a coding task in a software project you have not seen. List the searches "
    "you would run to find the existing files to change or read: identifiers, component, screen or "
    "class names, translation keys, file or folder names, as they are spelled in the code (code "
    "is usually English even when the task is not). One or two words each. Cover every part of "
    "the task with its own searches: screens, components, services, user-visible text and its "
    "translations (i18n, locales), styles, tests."
)
# Files that exist to hold credentials: never picked, whoever asks.
CREDENTIALS = re.compile(
    r"(^|/)(\.env[^/]*|[^/]*\.(env|pem|p8|p12|pfx|key|jks|keystore)"
    r"|[^/]*(adminsdk|service[-_]?account|credentials|secrets?)[^/]*\.(json|ya?ml|toml|txt)"
    r"|google-services\.json|googleservice-info\.plist|id_(rsa|ed25519|ecdsa))$",
    re.I,
)
# Documents describe the whole project: what it is, who makes it, what is planned. They are
# picked only when the task or the request names them.
DOCUMENT = re.compile(r"\.(md|mdx|markdown|rst|adoc|txt|docx?|pdf|odt)$", re.I)
NEEDED = (
    "A programmer asked for existing files of a project. For each file id answer true when the "
    "file is one of the files that a line of the request asks for, also when the real path or "
    "extension is a bit different from the guess. Answer false for a file that only uses the same "
    "words."
)
NARROW = (
    "You get a coding task and candidate files. For each file id answer true when the task must "
    "change that file, or cannot be done without reading it. Answer false for all others."
)


class SelectionError(Exception):
    pass


@dataclass
class Selection:
    paths: list[str]
    reasons: dict[str, str] = field(default_factory=dict)


def index_line(root: Path, rel: str) -> str:
    try:
        text = (root / rel).read_text(encoding="utf-8", errors="ignore")[:200_000]
    except OSError:
        return rel
    names: list[str] = []
    for m in SYMBOL.finditer(text):
        if m.group(1) not in names:
            names.append(m.group(1))
        if len(names) >= 12:
            break
    return f"{rel} ({text.count(chr(10)) + 1} lines): {', '.join(names)}"


def scores(searches: list[str], texts: dict[str, str]) -> dict[str, float]:
    """Files that match the searches, best first. A rare match counts more than a common one, a
    match in the path more than one in the content, a whole search word more than its parts."""
    weights: dict[str, float] = {}
    for search in searches:
        for word in re.findall(r"[\w-]+", search):
            weights[word.lower()] = 3.0
        for part in subwords(search):
            weights.setdefault(part.lower(), 1.0)
    score = dict.fromkeys(texts, 0.0)
    for word, weight in weights.items():
        if len(word) < 3:
            continue
        for factor, hits in (
            (2.0, [f for f in texts if word in f.lower()]),
            (1.0, [f for f, text in texts.items() if word in text]),
        ):
            for f in hits:
                score[f] += factor * weight * math.log((1 + len(texts)) / len(hits))
    return {f: score[f] for f in sorted(texts, key=lambda f: -score[f]) if score[f] > 0}


def rank(searches: list[str], texts: dict[str, str]) -> list[str]:
    return list(scores(searches, texts))


def _read(root: Path, rel: str) -> str:
    try:
        return (root / rel).read_text(encoding="utf-8", errors="ignore")[:MAX_TEXT].lower()
    except OSError:
        return ""


def _searchable(rel: str, asked: str) -> bool:
    p = Path(rel)
    if CREDENTIALS.search(rel):
        return False
    if DOCUMENT.search(rel) and not re.search(rf"(?<!\w){re.escape(p.stem)}(?!\w)", asked, re.I):
        return False
    return p.suffix.lower() not in BINARY_EXT | {".svg"} and p.name.lower() not in LOCK_FILES


async def _searches(backend: LLMBackend, task: str) -> list[str]:
    try:
        raw = await backend.complete_json(
            [{"role": "system", "content": PLAN}, {"role": "user", "content": task}],
            SEARCH_SCHEMA,
            max_tokens=MAX_TOKENS,
        )
    except Exception as e:  # any backend failure stops the task
        raise SelectionError(f"local model failed: {type(e).__name__}") from e
    items = raw.get("searches") if isinstance(raw, dict) else None
    return [x for x in items if isinstance(x, str)] if isinstance(items, list) else []


async def _narrow(
    backend: LLMBackend,
    task: str,
    candidates: list[str],
    lines: dict[str, str],
    system: str = NARROW,
) -> list[str]:
    """One yes/no per candidate. The schema requires an answer for each, so a small model cannot
    lose a file by forgetting it, or name one that does not exist."""
    ids = {f"f{i}": p for i, p in enumerate(candidates)}
    schema = {
        "type": "object",
        "properties": {k: {"type": "boolean"} for k in ids},
        "required": list(ids),
    }
    listing = "\n".join(f"{k}: {lines[p]}" for k, p in ids.items())
    try:
        raw = await backend.complete_json(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": f"Task:\n{task}\n\nFiles:\n{listing}"},
            ],
            schema,
            max_tokens=MAX_TOKENS,
        )
    except Exception as e:  # any backend failure stops the task
        raise SelectionError(f"local model failed: {type(e).__name__}") from e
    return [p for k, p in ids.items() if isinstance(raw, dict) and raw.get(k) is True]


async def select_files(
    backend: LLMBackend, task: str, root: Path, files: list[str], *, max_files: int = 12
) -> Selection:
    """The local model says what to search for, the project is searched, and the model decides on
    each hit. Choosing from a list of every file was slower and changed with a single character."""
    searches = await _searches(backend, task)
    texts = {rel: _read(root, rel) for rel in files if _searchable(rel, task)}
    candidates = rank(searches, texts)[:MAX_CANDIDATES]
    if not candidates:
        raise SelectionError("the local model's searches matched no file")
    lines = {rel: index_line(root, rel) for rel in candidates}
    paths = (await _narrow(backend, task, candidates, lines))[:max_files]
    if not paths:
        raise SelectionError("the local model chose no usable file")
    return Selection(paths)


async def find_needed(
    backend: LLMBackend,
    needs: list[str],
    root: Path,
    files: list[str],
    have: set[str],
    *,
    max_files: int = 12,
) -> list[str]:
    """Files Claude Code asked for while working (real names). May be empty."""
    asked = "\n".join(needs)
    texts = {rel: _read(root, rel) for rel in files if rel not in have and _searchable(rel, asked)}
    candidates = rank(needs, texts)[:MAX_CANDIDATES]
    if not candidates:
        return []
    lines = {rel: index_line(root, rel) for rel in candidates}
    return (await _narrow(backend, asked, candidates, lines, NEEDED))[:max_files]
