"""Pick the files a task needs, with the local model (ARCHITECTURE §9, §10.5).

It runs before the request path starts, never inside it.

The prompt holds original names and stays on this machine. No usable answer means the task does
not start: there is no keyword fallback and nothing is sent instead.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mahlas.llm.backend import LLMBackend

SYMBOL = re.compile(
    r"^\s*(?:export\s+)?(?:async\s+)?(?:def|class|function|fn|func|interface|struct|enum|const|let|var|type)\s+([A-Za-z_]\w*)",
    re.M,
)
BATCH_CHARS = 9000
MAX_TOKENS = 2000


def schema_for(paths: list[str], max_files: int) -> dict[str, Any]:
    """Only paths of this list can be written: a small model otherwise names files that do not
    exist (yet), and the real ones are lost."""
    item = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "enum": paths},
            "reason": {"type": "string", "maxLength": 120},
        },
        "required": ["path", "reason"],
    }
    return {
        "type": "object",
        "properties": {"files": {"type": "array", "items": item, "maxItems": max_files}},
        "required": ["files"],
    }


SYSTEM = (
    "You choose which files of a software project a coding task needs. You get the task and a "
    "list of files with their size and the names defined in them. Return only paths from the "
    "list, as few as the task allows (the files to change plus the ones they directly depend on "
    "or are tested by). The list is one part of the project: an empty answer is right when nothing "
    "in it is needed. Files the task will create are not in the list, leave them out. When the "
    "task changes one of several parallel files (one per language, platform or variant), return "
    "all of them."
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


def _batches(lines: list[str]) -> list[list[str]]:
    out: list[list[str]] = [[]]
    size = 0
    for line in lines:
        if size + len(line) > BATCH_CHARS and out[-1]:
            out.append([])
            size = 0
        out[-1].append(line)
        size += len(line) + 1
    return out


async def _ask(
    backend: LLMBackend, task: str, lines: list[str], known: list[str], max_files: int
) -> Selection:
    user = f"Task:\n{task}\n\nFiles:\n" + "\n".join(lines)
    try:
        raw = await backend.complete_json(
            [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
            schema_for(known, max_files),
            max_tokens=MAX_TOKENS,
        )
    except Exception as e:  # any backend failure stops the task
        raise SelectionError(f"local model failed: {type(e).__name__}") from e
    items = raw.get("files") if isinstance(raw, dict) else None
    sel = Selection([])
    for it in items if isinstance(items, list) else []:
        path = it.get("path") if isinstance(it, dict) else None
        if isinstance(path, str) and path in known and path not in sel.paths:
            sel.paths.append(path)
            sel.reasons[path] = str(it.get("reason", ""))[:200]
    return sel


async def _narrow(
    backend: LLMBackend, task: str, chosen: Selection, lines: dict[str, str]
) -> Selection:
    """Too many candidates: one yes/no per file. The schema requires an answer for each, so a
    small model cannot lose a file by forgetting it."""
    ids = {f"f{i}": p for i, p in enumerate(chosen.paths)}
    schema = {
        "type": "object",
        "properties": {k: {"type": "boolean"} for k in ids},
        "required": list(ids),
    }
    listing = "\n".join(f"{k}: {lines[p]}" for k, p in ids.items())
    try:
        raw = await backend.complete_json(
            [
                {"role": "system", "content": NARROW},
                {"role": "user", "content": f"Task:\n{task}\n\nFiles:\n{listing}"},
            ],
            schema,
            max_tokens=MAX_TOKENS,
        )
    except Exception as e:  # any backend failure stops the task
        raise SelectionError(f"local model failed: {type(e).__name__}") from e
    keep = [p for k, p in ids.items() if isinstance(raw, dict) and raw.get(k) is True]
    return Selection(keep, {p: chosen.reasons[p] for p in keep})


async def select_files(
    backend: LLMBackend, task: str, root: Path, files: list[str], *, max_files: int = 12
) -> Selection:
    lines = {rel: index_line(root, rel) for rel in files}
    chosen = Selection([])
    for batch in _batches(list(lines.values())):
        rels = [next(r for r, ln in lines.items() if ln == line) for line in batch]
        got = await _ask(backend, task, batch, rels, max_files)
        for p in got.paths:
            if p not in chosen.paths:
                chosen.paths.append(p)
                chosen.reasons[p] = got.reasons[p]
    if not chosen.paths:
        raise SelectionError("the local model chose no usable file")
    if len(chosen.paths) > max_files:
        chosen = await _narrow(backend, task, chosen, lines)
        if not chosen.paths:
            raise SelectionError("the local model chose no usable file")
    chosen.paths = chosen.paths[:max_files]
    chosen.reasons = {p: chosen.reasons[p] for p in chosen.paths}
    return chosen
