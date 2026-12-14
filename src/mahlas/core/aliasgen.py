"""Alias generation (ARCHITECTURE §4.5).

An alias is a pronounceable pseudo-word built from consonant-vowel syllables.

**Self-synchronizing construction.** The first letter of every alias comes from
``ONSET_FIRST`` and those letters never appear anywhere else in an alias. So an
alias occurrence can only start at an alias's first letter. With prefix-freedom
this gives, for the whole alias set:

- substring-free (an alias inside another would have to start at its first letter,
  making it a prefix),
- overlap-free (no proper suffix of an alias is a prefix of another), so a scan
  never finds a spurious alias across an alias and its neighbours.

That is what makes reverse matching and streaming holdback unambiguous.
``ONSET_FIRST`` letters also never occur in ``MAHLAS_SECRET_<hex>`` placeholders.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Callable, Iterator

ONSET_FIRST = "gjkpvz"
ONSET_REST = "bdlmnrst"
VOWELS = "aeiou"
CODA = "lnrs"
MIN_ALIAS_LEN = 5

assert not set(ONSET_FIRST) & set(ONSET_REST + VOWELS + CODA)


def _byte_stream(key: bytes, msg: bytes) -> Iterator[int]:
    block = hmac.new(key, msg, hashlib.sha256).digest()
    while True:
        yield from block
        block = hashlib.sha256(block).digest()


def candidate(key: bytes, norm: str, counter: int, min_len: int) -> str:
    """Deterministic candidate alias for ``norm`` (the ``counter``-th try)."""
    b = _byte_stream(key, f"alias\x00{norm}\x00{counter}".encode())
    word = ONSET_FIRST[next(b) % len(ONSET_FIRST)] + VOWELS[next(b) % len(VOWELS)]
    syllables = 1
    target = max(min_len, MIN_ALIAS_LEN)
    while len(word) < target or syllables < 2:
        if next(b) % 4 == 0:
            word += CODA[next(b) % len(CODA)]
        word += ONSET_REST[next(b) % len(ONSET_REST)] + VOWELS[next(b) % len(VOWELS)]
        syllables += 1
    return word


def is_valid_alias(word: str) -> bool:
    return (
        len(word) >= MIN_ALIAS_LEN
        and word[0] in ONSET_FIRST
        and not any(c in ONSET_FIRST for c in word[1:])
        and word.isascii()
        and word.isalpha()
        and word.islower()
    )


class AliasIndex:
    """The set of aliases in use, with the prefix-free check."""

    def __init__(self) -> None:
        self._aliases: set[str] = set()

    def __contains__(self, word: object) -> bool:
        return word in self._aliases

    def __len__(self) -> int:
        return len(self._aliases)

    def add(self, word: str) -> None:
        self._aliases.add(word)

    def conflicts(self, word: str) -> bool:
        if word in self._aliases:
            return True
        # Only aliases sharing the first two letters can be prefixes of each other.
        head = word[:2]
        return any(a.startswith(word) or word.startswith(a) for a in self._aliases if a[:2] == head)


def generate(
    key: bytes,
    norm: str,
    index: AliasIndex,
    *,
    forbidden: Callable[[str], bool] = lambda _w: False,
    max_tries: int = 10_000,
) -> str:
    """Pick an alias for term ``norm`` that is valid, prefix-free and not ``forbidden``.

    ``forbidden`` rejects words that are real vocabulary or that contain or
    are contained in a known sensitive term.
    """
    for counter in range(max_tries):
        word = candidate(key, norm, counter, len(norm))
        if not is_valid_alias(word) or index.conflicts(word) or forbidden(word):
            continue
        return word
    raise RuntimeError("alias space exhausted")  # pragma: no cover
