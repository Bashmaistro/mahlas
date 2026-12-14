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

import unicodedata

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
