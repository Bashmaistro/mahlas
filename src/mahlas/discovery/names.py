"""Person names that are also ordinary words: *Deniz* / "deniz", *Rose* / "rose" (§8).

There is no hand-written list of them. Every name of the gazetteer is hidden, unless the local
model answers two questions during the scan (never in the request path): the word is an ordinary
one in every line of the project that it was shown, and it has an everyday meaning at all. Either
question alone lets real names through; together they rarely do. No model, no answer or a doubtful
one: the name stays hidden.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Iterable
from typing import Any

from mahlas.core.casing import fold
from mahlas.core.split import iter_subwords
from mahlas.llm.backend import LLMBackend

LINES_PER_NAME = 12
LINE_CHARS = 140
MEANING_BATCH = 8
USE = (
    "You get one word that can be a person's name or an ordinary word, and numbered lines of a "
    "software project that contain it. For each line answer what the word is there: person (first "
    "name or surname of somebody: an author, customer, assignee, user, someone to ask), or word "
    "(its everyday meaning, a colour, size, variable, library or technical term). A word next to "
    "another name, after a role such as assignee, author or customer, or that somebody is asked or "
    "told something, is a person.\n"
    "Examples: 'assignee: kerem' person. 'Levent Bey imzaladı' person. 'Dr. Baker called' person. "
    "'Jordan from support' person. 'user: Gizem Ay' person. 'bakery.open()' word. 'levent "
    "genişliği' word. 'color: ruby' word. 'Ruby 3.2 is required' word."
)
MEANING = (
    "You get Turkish and English names. For each one say what the same spelling means as a common "
    "word of Turkish or English, in one to three English words and without repeating it (deniz: "
    "sea, rose: flower, black: dark colour, baker: makes bread). If it is used only as a name "
    '(Mehmet, William, Brittany), write "-". Do not write the origin or old meaning of a name.'
)


def _surely_person(line: str, s: int, e: int, all_names: Callable[[str], bool]) -> bool:
    """``@onur``, ``Güneş'in``, or next to another name: no need to ask."""
    if line[s - 1 : s] == "@":
        return True
    if line[s].isupper() and re.match(r"['’][^\W\d_]", line[e : e + 2]) and line[e + 1] != "s":
        return True
    before = re.search(r"([^\W\d_]+) $", line[:s])
    after = re.match(r" ([^\W\d_]+)", line[e:])
    return any(m is not None and all_names(fold(m[1])) for m in (before, after))


def lines_with(
    texts: Iterable[tuple[str, str]], names: set[str], is_name: Callable[[str], bool]
) -> dict[str, list[str]]:
    """Lines per name. Capitalized uses in running text come first: those may be people. A name
    that surely is a person somewhere is left out."""
    people: set[str] = set()
    likely: dict[str, list[str]] = {n: [] for n in names}
    other: dict[str, list[str]] = {n: [] for n in names}
    for _path, text in texts:
        for line in text.splitlines():
            for s, e in iter_subwords(line):
                norm = fold(line[s:e])
                if norm not in names or norm in people:
                    continue
                if _surely_person(line, s, e, is_name):
                    people.add(norm)
                    continue
                joined = line[s - 1 : s].isalnum() or line[e : e + 1].isalnum()
                group = likely if line[s].isupper() and not joined else other
                a = max(0, s - LINE_CHARS // 2)
                cut = re.sub(r"\s+", " ", line[a : a + LINE_CHARS]).strip()
                if len(group[norm]) < LINES_PER_NAME and cut not in group[norm]:
                    group[norm].append(cut)
    return {n: (likely[n] + other[n])[:LINES_PER_NAME] for n in names - people}


async def _ask(
    backend: LLMBackend, system: str, user: str, fields: dict[str, Any]
) -> dict[str, Any]:
    schema = {"type": "object", "properties": fields, "required": list(fields)}
    try:
        raw = await backend.complete_json(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            schema,
            max_tokens=25 * len(fields) + 50,
        )
    except Exception:  # the names stay hidden
        return {}
    return raw if isinstance(raw, dict) else {}


async def _never_a_person(backend: LLMBackend, name: str, lines: list[str]) -> bool:
    ids = [f"l{i}" for i in range(len(lines))]
    listing = "\n".join(f"{k}: {x}" for k, x in zip(ids, lines, strict=True))
    fields = {k: {"type": "string", "enum": ["person", "word"]} for k in ids}
    got = await _ask(backend, USE, f"Word: {name}\n{listing}", fields)
    return all(got.get(k) == "word" for k in ids)


async def _with_meaning(backend: LLMBackend, names: list[str]) -> set[str]:
    fields = {n: {"type": "string", "maxLength": 30} for n in names}
    got = await _ask(backend, MEANING, "\n".join(names), fields)
    out = set()
    for n in names:
        meaning = got.get(n)
        # A name repeated as its own meaning is no meaning.
        if isinstance(meaning, str) and re.search(r"\w", meaning) and fold(meaning.strip()) != n:
            out.add(n)
    return out


async def only_words(
    backend: LLMBackend,
    texts: Iterable[tuple[str, str]],
    names: set[str],
    is_name: Callable[[str], bool],
) -> set[str]:
    """The ``names`` that the project uses as ordinary words only."""
    found = {n: x for n, x in lines_with(texts, names, is_name).items() if x}
    order = sorted(found)
    used = await asyncio.gather(*(_never_a_person(backend, n, found[n]) for n in order))
    words = [n for n, ok in zip(order, used, strict=True) if ok]
    parts = [words[i : i + MEANING_BATCH] for i in range(0, len(words), MEANING_BATCH)]
    return set().union(*await asyncio.gather(*(_with_meaning(backend, x) for x in parts)))
