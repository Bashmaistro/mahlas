"""Case folding and casing transfer (ARCHITECTURE §4.6).

Rules:
- :func:`fold` is for **matching only**. It is length-preserving, so offsets in
  folded text equal offsets in the original. ``I``, ``ı``, ``İ`` and ``i`` all
  fold to ``i`` so Turkish surfaces match in every casing.
- Output is never produced with locale-free ``str.lower()`` / ``str.upper()`` on
  originals. Characters are mapped one by one with Turkish-aware case pairs.
"""

from __future__ import annotations

_TR_STRONG = frozenset("ğışĞİŞ")


def _fold_char(c: str) -> str:
    if c in "İIı":
        return "i"
    lo = c.lower()
    return lo if len(lo) == 1 else c


def fold(s: str) -> str:
    out = s.replace("İ", "i").replace("I", "i").replace("ı", "i").lower()
    if len(out) != len(s):  # some other expanding lowercase mapping
        out = "".join(_fold_char(c) for c in s)
    return out


def is_turkish(s: str) -> bool:
    return any(c in _TR_STRONG for c in s)


def upper_char(c: str, turkish: bool) -> str:
    if c == "i":
        return "İ" if turkish else "I"
    if c == "ı":
        return "I"
    u = c.upper()
    return u if len(u) == 1 else c


def lower_char(c: str, turkish: bool) -> str:
    if c == "I":
        return "ı" if turkish else "i"
    if c == "İ":
        return "i"
    lo = c.lower()
    return lo if len(lo) == 1 else c


def is_all_upper(s: str) -> bool:
    return any(c.isupper() for c in s) and not any(c.islower() for c in s)


def is_all_lower(s: str) -> bool:
    return not any(c.isupper() for c in s)


def is_title(s: str) -> bool:
    return (
        len(s) > 1
        and s[0].isupper()
        and not any(c.isupper() for c in s[1:])
        and any(c.islower() for c in s[1:])
    )


def apply_alias_case(original_surface: str, alias_norm: str) -> str:
    """Alias surface for an observed original surface.

    ``alias_norm`` is lowercase ASCII and at least as long as the original, which
    makes this mapping injective over surfaces of the same term.
    """
    if is_all_upper(original_surface):
        return alias_norm.upper()
    return "".join(
        ch.upper() if j < len(original_surface) and original_surface[j].isupper() else ch
        for j, ch in enumerate(alias_norm)
    )


def derive_original(alias_surface: str, base_original: str) -> str:
    """Original surface for a never-observed alias surface (lower, UPPER, Title, char-wise)."""
    tr = is_turkish(base_original)
    if is_all_upper(alias_surface):
        return "".join(upper_char(c, tr) for c in base_original)
    if is_all_lower(alias_surface):
        return "".join(lower_char(c, tr) for c in base_original)
    if is_title(alias_surface):
        return upper_char(base_original[0], tr) + "".join(
            lower_char(c, tr) for c in base_original[1:]
        )
    return "".join(
        upper_char(c, tr)
        if j < len(alias_surface) and alias_surface[j].isupper()
        else lower_char(c, tr)
        for j, c in enumerate(base_original)
    )
