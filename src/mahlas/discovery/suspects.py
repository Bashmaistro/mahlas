"""Compound names that are likely products or features (ARCHITECTURE §8).

``FooTogether`` is two words that look harmless one by one, so the term rules miss it. But a
compound written in comments, UI texts and docs that is never an identifier in the code is most
likely the name of something. Those are hidden unless the local model knows them as public names,
and the user can undo each one.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

from mahlas.core.casing import fold
from mahlas.llm.backend import LLMBackend

COMPOUND = re.compile(r"(?<![\w@#./-])[A-Z][a-zçğıöşü]+(?:[A-Z][a-zçğıöşü]+)+(?![\w(/-]|\.\w)")
IDENT = re.compile(r"\b[A-Za-z_]\w*\b")
PROSE_EXT = frozenset({".md", ".rst", ".txt", ".adoc", ".html"})
CODE_EXT = frozenset(
    ".ts .tsx .js .jsx .mjs .cs .py .java .kt .swift .go .rs .rb .php .dart .m .mm .c .h .cpp "
    ".sql .css .scss .vue .svelte".split()
)
_PROSE = re.compile(
    r"/\*.*?\*/|//[^\n]*|(?m:^[ \t]*#[^\n]*)"
    r"|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`",
    re.S,
)
_MARKUP = re.compile(r">[^<>{}\n;=]+<")  # text between tags
MARKUP_EXT = frozenset({".tsx", ".jsx", ".vue", ".svelte"})
SUSPECT = "compound"  # the `source` of these decisions
MAX_SUSPECTS = 60
MAX_TEXT = 400_000
MAX_LINE = 2_000  # longer lines are data or minified code, not prose
_SYSTEM = (
    "For each name answer true if it is a publicly known product, company, technology, library, "
    "format or API (for example GitHub, TypeScript, WhatsApp, PostgreSQL). Answer false if you do "
    "not know it or are not sure."
)


def split_prose(rel: str, text: str) -> tuple[str, str]:
    """(comments, strings and documents; everything else)."""
    ext = Path(rel).suffix.lower()
    if ext in PROSE_EXT:
        return text, ""
    if ext not in CODE_EXT:
        return "", text
    prose, code = _PROSE.findall(text), _PROSE.sub(" ", text)
    if ext in MARKUP_EXT:
        prose += _MARKUP.findall(code)
        code = _MARKUP.sub("> <", code)
    return "\n".join(prose), code


def find_suspects(
    texts: Iterable[tuple[str, str]], public: Iterable[str] = (), min_count: int = 2
) -> list[tuple[str, int]]:
    """``(name, count)``, most frequent first. ``public``: dependency names."""
    prose: Counter[str] = Counter()
    code: set[str] = set()
    for rel, raw in texts:
        text = "\n".join(x for x in raw[:MAX_TEXT].splitlines() if len(x) <= MAX_LINE)
        words, rest = split_prose(rel, text)
        prose.update(COMPOUND.findall(words))
        code.update(m.group() for m in IDENT.finditer(rest))
        code.add(Path(rel).name.split(".")[0])
    known = {re.sub(r"[\W_]", "", fold(p.rsplit("/", 1)[-1])) for p in public}
    return [
        (w, n)
        for w, n in prose.most_common()
        if n >= min_count and w not in code and fold(w) not in known
    ][:MAX_SUSPECTS]


async def drop_public(backend: LLMBackend, names: list[str]) -> list[str]:
    """Names the local model does not know as public. Any failure keeps all of them hidden."""
    if not names:
        return []
    ids = {f"n{i}": n for i, n in enumerate(names)}
    schema = {
        "type": "object",
        "properties": {k: {"type": "boolean"} for k in ids},
        "required": list(ids),
    }
    listing = "\n".join(f"{k}: {n}" for k, n in ids.items())
    messages = [{"role": "system", "content": _SYSTEM}, {"role": "user", "content": listing}]
    try:
        raw = await backend.complete_json(messages, schema, max_tokens=20 * len(ids) + 100)
    except Exception:
        return names
    return [n for k, n in ids.items() if not (isinstance(raw, dict) and raw.get(k) is True)]
