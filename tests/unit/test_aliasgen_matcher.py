from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from mahlas.core.aliasgen import AliasIndex, candidate, generate, is_valid_alias
from mahlas.core.matcher import Automaton

KEY = b"k" * 32


def test_candidate_is_deterministic_and_long_enough() -> None:
    a = candidate(KEY, "globex", 0, 6)
    assert a == candidate(KEY, "globex", 0, 6)
    assert a != candidate(KEY, "globex", 1, 6)
    assert len(a) >= 6 and is_valid_alias(a)
    assert len(candidate(KEY, "averyveryverylongterm", 0, 21)) >= 21


def test_generated_set_is_prefix_free_substring_free_overlap_free() -> None:
    index = AliasIndex()
    words = []
    for i in range(1500):
        w = generate(KEY, f"term{i}", index)
        index.add(w)
        words.append(w)
    assert len(set(words)) == len(words)
    for w in words:
        assert is_valid_alias(w)
    joined = "|".join(words)
    for w in words[:200]:
        # Occurs only at its own position: no alias inside another or across neighbours.
        assert joined.count(w) == 1
    # Overlap-free: no proper suffix of one alias is a proper prefix of another.
    prefixes = {w[:i] for w in words for i in range(1, len(w))}
    for w in words:
        for i in range(1, len(w)):
            assert w[i:] not in prefixes


def test_generate_respects_forbidden() -> None:
    index = AliasIndex()
    first = generate(KEY, "x", index)
    second = generate(KEY, "x", index, forbidden=lambda w: w == first)
    assert first != second


@settings(max_examples=50)
@given(
    st.lists(st.text(alphabet="abcxyz", min_size=1, max_size=4), min_size=1, max_size=8),
    st.text(alphabet="abcxyz", max_size=40),
)
def test_automaton_finds_all_occurrences(keys: list[str], hay: str) -> None:
    auto = Automaton((k, k) for k in keys)
    found = {(s, e) for s, e, _ in auto.iter(hay)}
    expected = {(i, i + len(k)) for k in set(keys) for i in range(len(hay)) if hay.startswith(k, i)}
    assert found == expected


def test_empty_automaton() -> None:
    auto: Automaton[int] = Automaton([])
    assert not auto
    assert list(auto.iter("abc")) == []
