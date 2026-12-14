"""Invariants in strict mode: unknown sub-words are pseudonymized (ARCHITECTURE §4.8, D4, D8).

Model text here also contains words the model invented ("Frobnicator"): they are
learned as SAFE when reversed, which keeps I3 (and prompt caching) intact.
"""

from __future__ import annotations

import os

from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from mahlas.core.transform import Transformer
from mahlas.discovery.vocabulary import get_vocabulary
from tests.conftest import CANARIES, KEY
from tests.property.test_invariants import GLUE, no_preexisting_pseudonyms, texts

SETTINGS = settings(
    max_examples=int(os.environ.get("MAHLAS_EXAMPLES", "300")) // 2,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
WORDS = st.text(alphabet="abcdefghilmnorstuyzçğışöü", min_size=3, max_size=9)
prose = st.lists(
    st.one_of(WORDS, texts, st.sampled_from([" ", "\n", "Loan", "müşteri"])), max_size=10
).map(" ".join)


def make_strict() -> Transformer:
    t = Transformer(KEY, strict=True, is_safe_word=get_vocabulary().is_safe)
    for term, cat in CANARIES:
        t.add_term(term, cat)
    t.add_safe("Contoso")
    return t


@SETTINGS
@given(prose)
def test_strict_i1_i2_i6(x: str) -> None:
    t = make_strict()
    assume(no_preexisting_pseudonyms(t, x))
    segs = t.forward_segments(x)
    assert "".join(o for o, _ in segs) == x
    y = t.forward(x)
    assert y.count("\n") == x.count("\n")
    assert t.reverse(y) == x
    assert t.leaks(y) == []


INVENTED = ["Frobnicator", "quuxify", "Blorpt", "zarnog", "Wibblex"]


@SETTINGS
@given(
    prose,
    st.lists(
        st.tuples(
            st.integers(0, 50),
            st.sampled_from(["lower", "upper", "title"]),
            st.sampled_from(GLUE + INVENTED),
            st.sampled_from(GLUE + INVENTED),
        ),
        max_size=6,
    ),
)
def test_strict_i3_with_invented_words(x: str, edits: list[tuple[int, str, str, str]]) -> None:
    t = make_strict()
    assume(no_preexisting_pseudonyms(t, x))
    y = t.forward(x)
    assume(all(len(v) == 1 for v in t.variants.values()))
    aliases = sorted(t.by_alias)
    parts = [y]
    for i, style, left, right in edits:
        base = aliases[i % len(aliases)]
        a = {"lower": base, "upper": base.upper(), "title": base.capitalize()}[style]
        parts.append(f" {left} {a} {right} ")
    y2 = "".join(parts)
    assert t.forward(t.reverse(y2)) == y2


@SETTINGS
@given(prose, st.lists(st.integers(1, 9), min_size=1, max_size=30))
def test_strict_i7_stream(x: str, cuts: list[int]) -> None:
    t = make_strict()
    assume(no_preexisting_pseudonyms(t, x))
    y = t.forward(x)
    r = t.text_reverser()
    out, pos, i = [], 0, 0
    while pos < len(y):
        n = cuts[i % len(cuts)]
        out.append(r.feed(y[pos : pos + n]))
        pos += n
        i += 1
    out.append(r.flush())
    assert "".join(out) == x


def test_strict_examples() -> None:
    t = make_strict()
    x = "Ahmet Bey'e sor: GlobexLoanService için Zorbatron modülünü müşterilerden ayır."
    y = t.forward(x)
    for word in ["Ahmet", "Globex", "Zorbatron"]:
        assert word not in y
    for word in ["Bey", "Loan", "Service", "için", "modülünü", "müşterilerden"]:
        assert word in y
    assert t.reverse(y) == x


def test_model_words_become_safe_for_the_session() -> None:
    t = make_strict()
    assert t.reverse("Let us add a Frobnicator helper.") == "Let us add a Frobnicator helper."
    assert t.forward("Frobnicator") == "Frobnicator"
    # A word the user sent first stays pseudonymized even if the model writes it later (D8).
    y = t.forward("Zorbatron")
    assert y != "Zorbatron"
    t.reverse("plain Zorbatron")
    assert t.forward("Zorbatron") == y


def test_hashes_and_placeholders_are_not_words() -> None:
    t = make_strict()
    x = "sha512-9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08 MAHLAS_SECRET_ABCDEF"
    assert t.forward(x) == x


def test_forward_cache_is_invalidated_by_new_secrets() -> None:
    t = make_strict()
    text = "the token hunter2xyzw appears here without any key name context at all."
    first = t.forward(text)
    assert "MAHLAS_SECRET_" not in first  # no context: not detected as a secret yet
    assert t.forward(text) == first  # served from the cache
    t.forward('password = "hunter2xyzw"')  # now the value is a known secret
    second = t.forward(text)
    assert "hunter2xyzw" not in second and "MAHLAS_SECRET_" in second
    assert t.reverse(second) == text
