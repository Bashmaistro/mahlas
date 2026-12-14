"""Thin typed wrapper over pyahocorasick (ARCHITECTURE §4.8, §4.9, §6)."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Generic, TypeVar

import ahocorasick

T = TypeVar("T")


class Automaton(Generic[T]):
    """Exact multi-pattern matcher. Keys must already be in the form searched for
    (e.g. folded). One key may carry several payloads."""

    def __init__(self, items: Iterable[tuple[str, T]]) -> None:
        table: dict[str, list[T]] = {}
        for key, payload in items:
            if key:
                table.setdefault(key, []).append(payload)
        self._auto: ahocorasick.Automaton | None = None
        self.max_len = max((len(k) for k in table), default=0)
        self.keys = frozenset(table)
        if table:
            auto = ahocorasick.Automaton()
            for key, payloads in table.items():
                auto.add_word(key, (len(key), payloads))
            auto.make_automaton()
            self._auto = auto

    def __bool__(self) -> bool:
        return self._auto is not None

    def iter(self, haystack: str) -> Iterator[tuple[int, int, T]]:
        """Yield ``(start, end, payload)`` for every occurrence (overlaps included)."""
        if self._auto is None or not haystack:
            return
        for end_incl, (length, payloads) in self._auto.iter(haystack):
            end = end_incl + 1
            for p in payloads:
                yield end - length, end, p
