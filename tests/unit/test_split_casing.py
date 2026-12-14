from __future__ import annotations

import pytest

from mahlas.core.casing import (
    apply_alias_case,
    derive_original,
    fold,
    is_all_upper,
    is_title,
)
from mahlas.core.split import is_boundary, subwords


@pytest.mark.parametrize(
    ("text", "parts"),
    [
        ("GlobexLoanInterestCalculator", ["Globex", "Loan", "Interest", "Calculator"]),
        ("loanService", ["loan", "Service"]),
        ("HTTPServer", ["HTTP", "Server"]),
        ("v2Api", ["v", "2", "Api"]),
        (
            "src/Globex.Integration/GlobexClient.cs",
            ["src", "Globex", "Integration", "Globex", "Client", "cs"],
        ),
        ("snake_case-and.dots", ["snake", "case", "and", "dots"]),
        ("kasırgaServisi", ["kasırga", "Servisi"]),
        ("İstanbulŞubesi", ["İstanbul", "Şubesi"]),
        ("IŞIKHesap", ["IŞIK", "Hesap"]),
        ("GLOBEX", ["GLOBEX"]),
        ("", []),
    ],
)
def test_subwords(text: str, parts: list[str]) -> None:
    assert subwords(text) == parts


def test_boundary_rules() -> None:
    assert is_boundary("mesaj", 0)
    assert not is_boundary("mesaj", 4)  # 'mesa' inside 'mesaj' is not a sub-word
    assert is_boundary("myGlobex", 2)
    assert is_boundary("GLOBEXClient", 6)  # acronym end
    assert not is_boundary("GLOBEXCLIENT", 6)


def test_fold_is_length_preserving_and_turkish_insensitive() -> None:
    for s in ["İstanbul", "ISTANBUL", "ıstanbul", "IŞIK", "Işık", "ışık", "Straße", "ΟΔΟΣ"]:
        assert len(fold(s)) == len(s)
    assert fold("İstanbul") == fold("ISTANBUL") == fold("istanbul") == fold("ıstanbul")
    assert fold("IŞIK") == fold("Işık") == fold("ışık")


def test_case_predicates() -> None:
    assert is_all_upper("GLOBEX") and not is_all_upper("Globex")
    assert is_title("Globex") and not is_title("GLOBEX") and not is_title("GloBex")


@pytest.mark.parametrize(
    ("original", "alias"),
    [
        ("globex", "velmora"),
        ("Globex", "Velmora"),
        ("GLOBEX", "VELMORA"),
        ("GloBex", "VelMora"),
        ("gLOBEX", "vELMORa"),
    ],
)
def test_apply_alias_case(original: str, alias: str) -> None:
    assert apply_alias_case(original, "velmora") == alias


def test_apply_alias_case_injective() -> None:
    import itertools

    seen: dict[str, str] = {}
    for bits in itertools.product([0, 1], repeat=6):
        surface = "".join(c.upper() if b else c for c, b in zip("globex", bits, strict=True))
        a = apply_alias_case(surface, "velmora")
        assert a not in seen, (surface, seen.get(a))
        seen[a] = surface


@pytest.mark.parametrize(
    ("alias_surface", "base", "expected"),
    [
        ("VELMORA", "Globex", "GLOBEX"),
        ("velmora", "Globex", "globex"),
        ("Velmora", "globex", "Globex"),
        # Turkish: never corrupt I/ı/İ/i.
        ("TIRASKO", "Işık", "IŞIK"),
        ("tirasko", "IŞIK", "ışık"),
        ("PALENOR", "İstanbul", "İSTANBUL"),
        ("palenor", "İSTANBUL", "istanbul"),
        ("Palenor", "İSTANBUL", "İstanbul"),
        ("Palenor", "ıstanbul", "Istanbul"),  # dotless base stays dotless
    ],
)
def test_derive_original(alias_surface: str, base: str, expected: str) -> None:
    assert derive_original(alias_surface, base) == expected


from hypothesis import given  # noqa: E402
from hypothesis import strategies as st  # noqa: E402


@given(st.text(alphabet="aBcDİıŞş09_ .-̇é", max_size=40))
def test_iter_subwords_matches_reference(text: str) -> None:
    from mahlas.core.split import iter_subwords, subword_spans

    assert list(iter_subwords(text)) == subword_spans(text)
