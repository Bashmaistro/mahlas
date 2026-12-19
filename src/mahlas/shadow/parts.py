"""The local model picks which parts of the chosen files a task needs (ARCHITECTURE §10.5).

Like file selection: before the request path, one yes/no per piece. A wrong "no" is not fatal,
Claude can ask for a hidden part.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from pathlib import Path

from mahlas.core.split import subwords
from mahlas.llm.backend import LLMBackend
from mahlas.shadow.brief import must_keep
from mahlas.shadow.partial import MIN_LINES, blocks, outer
from mahlas.shadow.select import rank, scores
from mahlas.shadow.workspace import Shadow

Ranges = list[tuple[int, int]]
MAX_PIECES = 24
PIECE_CHARS = 1500
NAMED_PIECES = 3
FALLBACK_PIECES = 2
MAX_SHOWN = 5  # pieces per file; Claude asks for more if it needs them
PARALLEL = 0.8  # this similar in structure: one decision for both files
SYSTEM = (
    "You get a coding task and one file of the project in numbered pieces. For each piece answer "
    "true when the task changes that piece, adds code next to it, or uses something defined in "
    "it. Answer false for all other pieces. In a translation file, true is the section that the "
    "new texts belong to."
)
_PART = re.compile(r"\bparts?\s*#?(\d+(?:\s*(?:,|and|-)\s*\d+)*)", re.I)


def _stem(name: str) -> str:
    """Of a path only the file name: folder names like ``services`` match everywhere."""
    return Path(name).stem if "/" in name or "\\" in name else name


def _inside(where: str) -> str:
    return f" (inside: {where[:200]})" if where else ""


async def choose_parts(backend: LLMBackend, task: str, rel: str, text: str) -> Ranges | None:
    """Line ranges to show, or None to show the file whole (short files)."""
    lines = text.split("\n")
    if len(lines) < MIN_LINES:
        return None
    pieces = blocks(lines)
    body = {f"p{i}": "\n".join(lines[a:b]) for i, (a, b) in enumerate(pieces)}
    where = {f"p{i}": " > ".join(outer(lines, a)) for i, (a, _) in enumerate(pieces)}
    texts = {k: f"{where[k]}\n{v}".lower() for k, v in body.items()}
    # Identifiers in the task point at code in any language; its prose only matches by chance.
    names = [_stem(x) for x in must_keep(task) if not x[0].isdigit()]
    hits = scores(names, texts)
    best = max(hits.values(), default=0.0)
    named = [k for k, v in hits.items() if v >= best / 3][:NAMED_PIECES]
    ranked = list(dict.fromkeys(named + rank([task], texts)))
    asked = sorted(ranked[:MAX_PIECES], key=lambda k: int(k[1:])) or list(body)[:MAX_PIECES]
    schema = {
        "type": "object",
        "properties": {k: {"type": "boolean"} for k in asked},
        "required": asked,
    }
    listing = "\n\n".join(f"--- {k}{_inside(where[k])}\n{body[k][:PIECE_CHARS]}" for k in asked)
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": f"Task:\n{task}\n\nFile: {rel}\n\n{listing}"},
    ]
    try:
        raw = await backend.complete_json(messages, schema, max_tokens=12 * len(asked) + 50)
    except Exception:
        raw = None
    keep = {k for k in asked if isinstance(raw, dict) and raw.get(k) is True} | set(named)
    best_first = [k for k in ranked if k in keep] + [k for k in asked if k not in ranked]
    picked = [k for k in best_first if k in keep][:MAX_SHOWN] or ranked[:FALLBACK_PIECES]
    chosen = sorted(int(k[1:]) for k in picked)
    return [pieces[i] for i in chosen]


def _outline(text: str) -> list[str]:
    """What parallel files (one per language, say) have in common: keys, not values."""
    return [re.split(r"[:=(\"'`]", line, maxsplit=1)[0].strip() for line in text.split("\n")]


def same_ranges(a: str, b: str, ranges: Ranges) -> Ranges | None:
    """``ranges`` of file ``a`` as ranges of its parallel file ``b``; None if not parallel."""
    m = SequenceMatcher(None, _outline(a), _outline(b), autojunk=False)
    if m.real_quick_ratio() < PARALLEL or m.ratio() < PARALLEL:
        return None
    out: Ranges = []
    matching = m.get_matching_blocks()
    for x, y in ranges:
        hit = [j + k for i, j, n in matching for k in range(n) if x <= i + k < y]
        if hit:
            out.append((min(hit), max(hit) + 1))
    return out


async def parts_of(
    backend: LLMBackend, task: str, root: Path, rels: list[str]
) -> dict[str, Ranges]:
    out: dict[str, Ranges] = {}
    done: list[tuple[str, str]] = []
    for rel in rels:
        try:
            text = (root / rel).read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue  # add_files reports it
        got: Ranges | None = None
        for other, other_text in done:
            if Path(other).parent == Path(rel).parent and Path(other).suffix == Path(rel).suffix:
                got = same_ranges(other_text, text, out[other])
                if got:
                    break
        got = got or await choose_parts(backend, task, rel, text)
        if got is not None:
            out[rel] = got
            done.append((rel, text))
    return out


def _mentioned(line: str, have: list[str]) -> str | None:
    """The shadow file a request line is about: its path, or a file name only one file has."""
    for rel in sorted(have, key=len, reverse=True):
        if rel in line:
            return rel
    named = [r for r in have if re.search(rf"(?<![\w.]){re.escape(Path(r).name)}(?!\w)", line)]
    return named[0] if len(named) == 1 else None


def _numbers(line: str) -> list[int]:
    out: list[int] = []
    for m in _PART.finditer(line):
        nums = [int(x) for x in re.findall(r"\d+", m.group(1))]
        out += range(nums[0], nums[1] + 1) if "-" in m.group(1) and len(nums) == 2 else nums
    return out


def split_wants(
    wanted: list[str], sh: Shadow
) -> tuple[list[tuple[str, int, Ranges | None]], list[str]]:
    """Requests for hidden parts ``(file, part, ranges or all)``, and requests for other files.

    "path: part 3" shows that part. "path: someName" shows the pieces of hidden parts with that
    name. A bare path shows all of the file."""
    parts: list[tuple[str, int, Ranges | None]] = []
    files: list[str] = []
    have = sh.manifest_real()
    for line in wanted:
        rel = _mentioned(line, have)
        hidden = sh.hidden_parts(rel) if rel else {}
        if rel is None or not hidden:
            if rel is None:
                files.append(line)
            continue
        numbers = [n for n in _numbers(line) if n in hidden]
        if numbers:
            parts += [(rel, n, None) for n in numbers]
            continue
        rest = line.replace(rel, " ").replace(Path(rel).name, " ")
        words = [w for w in re.findall(r"\w{4,}", rest) if not w.isdigit()]
        if not words:
            parts += [(rel, n, None) for n in hidden]
            continue
        lines = (sh.root / rel).read_bytes().decode("utf-8", "replace").split("\n")
        exact = [w for w in words if len(subwords(w)) > 1] or words
        for n, (a, b) in hidden.items():
            hits = [
                (a + x, a + y)
                for x, y in blocks(lines[a:b])
                if any(re.search(rf"\b{re.escape(w)}\b", "\n".join(lines[a + x : a + y]), re.I)
                       for w in exact)
            ]  # fmt: skip
            if hits:
                parts.append((rel, n, hits))
    return parts, files
