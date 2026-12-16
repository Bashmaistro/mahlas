"""A term written joined or separated is the same term (ARCHITECTURE §4.4, found in a real run:
'Pied Piper' left the machine because the scan only knew 'piedpiper')."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mahlas.core.transform import Transformer
from tests.conftest import KEY

SPELLINGS = ["piedpiper", "PiedPiper", "Pied Piper", "pied-piper", "PIED_PIPER", "pied\tpiper"]


def make(term: str = "piedpiper") -> Transformer:
    t = Transformer(KEY)
    t.add_term(term, "org")
    return t


@pytest.mark.parametrize("term", ["piedpiper", "Pied Piper", "pied-piper"])
@pytest.mark.parametrize("spelling", SPELLINGS)
def test_every_spelling_is_hidden_and_round_trips(term: str, spelling: str) -> None:
    t = make(term)
    text = f"Keep the {spelling} contract."
    assert t.leaks(text)  # the leak guard sees it too
    out = t.forward(text)
    assert "pied" not in out.lower() and "piper" not in out.lower()
    assert t.reverse(out) == text
    assert t.forward(t.reverse(out)) == out
    assert not t.leaks(out)


def test_plural_and_glued_suffix_are_hidden() -> None:
    t = make()
    out = t.forward("two Pied Pipers and pied_piper_client")
    assert "iper" not in out.lower()


@pytest.mark.parametrize(
    "text",
    ["pied\npiper", "pied  piper", "pied.piper", "the pi edpiper shop", "p iedpiper"],
)
def test_no_join_across_lines_runs_dots_or_tiny_pieces(text: str) -> None:
    t = make()
    assert t.forward(text) == text


def test_short_terms_are_not_joined() -> None:
    t = Transformer(KEY)
    t.add_term("mesa", "codename")
    assert t.forward("the mes a here") == "the mes a here"


@given(
    st.lists(
        st.sampled_from([*SPELLINGS, "pied", "piper", " ", "-", "_", "\n", "x", "Loan", "."]),
        max_size=10,
    )
)
def test_round_trip_property(parts: list[str]) -> None:
    t = make()
    text = "".join(parts)
    out = t.forward(text)
    assert out.count("\n") == text.count("\n")
    assert t.reverse(out) == text
    assert t.forward(text) == out
    assert not t.leaks(out)
