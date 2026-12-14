"""Span collection, overlap resolution and single-pass rewrite (ARCHITECTURE §4.8)."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import IntEnum


class Kind(IntEnum):
    """Span priority: higher wins an overlap."""

    UNKNOWN = 0
    TERM = 1
    PII = 2
    SECRET = 3


@dataclass(frozen=True, slots=True)
class Span:
    start: int
    end: int
    kind: Kind
    ref: str
    """What the span refers to: a term norm, a PII kind, ``secret``, ..."""

    def __len__(self) -> int:
        return self.end - self.start


def resolve_by_priority(spans: Iterable[Span]) -> list[Span]:
    """Forward resolution: higher priority, then longer, then leftmost. Result sorted by start."""
    chosen: list[Span] = []
    taken: list[tuple[int, int]] = []
    for sp in sorted(spans, key=lambda s: (-s.kind, -(s.end - s.start), s.start, s.ref)):
        if any(sp.start < e and s < sp.end for s, e in taken):
            continue
        chosen.append(sp)
        taken.append((sp.start, sp.end))
    chosen.sort(key=lambda s: s.start)
    return chosen


def resolve_leftmost_longest(spans: Iterable[Span]) -> list[Span]:
    """Reverse resolution: leftmost, then longest."""
    out: list[Span] = []
    pos = -1
    for sp in sorted(spans, key=lambda s: (s.start, -(s.end - s.start), s.ref)):
        if sp.start >= pos:
            out.append(sp)
            pos = sp.end
    return out


def rewrite(text: str, spans: list[Span], replace: Callable[[Span, str], str]) -> str:
    """Replace each span (sorted, non-overlapping) with ``replace(span, surface)``."""
    if not spans:
        return text
    parts: list[str] = []
    pos = 0
    for sp in spans:
        parts.append(text[pos : sp.start])
        parts.append(replace(sp, text[sp.start : sp.end]))
        pos = sp.end
    parts.append(text[pos:])
    return "".join(parts)
