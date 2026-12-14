"""Sub-word splitting (ARCHITECTURE §4.2).

Split points:
- non-alphanumerics,
- lower -> Upper (``loanService`` -> ``loan|Service``),
- acronym end (``HTTPServer`` -> ``HTTP|Server``),
- letter <-> digit (``v2Api`` -> ``v|2|Api``).

Unicode-aware: Turkish letters are letters, and combining marks stick to the
letter before them.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator

_U, _L, _D, _O = 1, 2, 3, 0


def _cls(c: str) -> int:
    if c.isdigit():
        return _D
    if c.isalpha():
        return _U if c.isupper() else _L
    if unicodedata.category(c).startswith("M"):
        return _L  # combining mark: part of the letter before it
    return _O


def is_boundary(text: str, i: int) -> bool:
    """True if position ``i`` (between ``text[i-1]`` and ``text[i]``) is a sub-word boundary."""
    if i <= 0 or i >= len(text):
        return True
    a = _cls(text[i - 1])
    b = _cls(text[i])
    if a == _O or b == _O:
        return True
    if (a == _D) != (b == _D):
        return True
    if a == _L and b == _U:
        return True
    if a == _U and b == _U and i + 1 < len(text) and _cls(text[i + 1]) == _L:
        return True
    return False


def subword_spans(text: str) -> list[tuple[int, int]]:
    """Return ``(start, end)`` spans of every sub-word in ``text``."""
    spans: list[tuple[int, int]] = []
    start = -1
    for i, c in enumerate(text):
        alnum = _cls(c) != _O
        if not alnum:
            if start >= 0:
                spans.append((start, i))
                start = -1
            continue
        if start < 0:
            start = i
        elif is_boundary(text, i):
            spans.append((start, i))
            start = i
    if start >= 0:
        spans.append((start, len(text)))
    return spans


def subwords(text: str) -> list[str]:
    return [text[s:e] for s, e in subword_spans(text)]


def _mark_class() -> str:
    """Regex class of combining marks (BMP), which ``\\w`` does not include."""
    ranges: list[tuple[int, int]] = []
    for cp in range(0x300, 0x10000):
        if unicodedata.category(chr(cp)).startswith("M"):
            if ranges and ranges[-1][1] == cp - 1:
                ranges[-1] = (ranges[-1][0], cp)
            else:
                ranges.append((cp, cp))
    return "".join(f"\\u{a:04x}-\\u{b:04x}" for a, b in ranges)


_RUN = re.compile(r"(?:[^\W_]|[" + _mark_class() + r"])+")


def _simple(run: str) -> bool:
    """One sub-word with no internal split point: lower, UPPER or Title letters only."""
    if not run.isalpha():
        return run.isdigit()
    return run.islower() or run.isupper() or (run[0].isupper() and run[1:].islower())


def iter_subwords(text: str) -> Iterator[tuple[int, int]]:
    """Fast equivalent of :func:`subword_spans` for large inputs."""
    for m in _RUN.finditer(text):
        run = m.group()
        if _simple(run):
            yield m.start(), m.end()
            continue
        base = m.start()
        for s, e in subword_spans(run):
            yield base + s, base + e


_HEX = frozenset("0123456789abcdefABCDEF")


def is_hex_literal(text: str, start: int, end: int) -> bool:
    """``text[start:end]`` is the ``xffff`` part of a ``0xffff`` literal."""
    return (
        start > 0
        and text[start - 1] == "0"
        and text[start] in "xX"
        and end - start > 1
        and all(c in _HEX for c in text[start + 1 : end])
    )
