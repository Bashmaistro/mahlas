"""Invariants I1-I4, I7 (text level) and I8 (ARCHITECTURE §4.10).

Domain notes, stated so nobody "fixes" a failure by narrowing them further:
- Input never already contains an alias, placeholder or fake (aliases are
  generated to be absent from the repo, §4.5).
- I3 model text glues alias surfaces to ordinary words and separators. Gluing
  that forms a *different* sensitive term across the join is out of scope.
- I3 also excludes terms that needed a second alias variant. That happens only
  when two Turkish surfaces collide on casing (``Initech`` / ``İnitech``): both
  aliases then legitimately reverse to the same lowercase original.
"""

from __future__ import annotations

import os

from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from mahlas.core.casing import fold
from mahlas.core.transform import Transformer
from tests.conftest import CANARIES, make_transformer

SETTINGS = settings(
    max_examples=int(os.environ.get("MAHLAS_EXAMPLES", "300")),
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)

SURFACES = [s for term, _ in CANARIES for s in {term, term.upper(), term.lower()}] + [
    "GloBex",
    "KASIRGAServisi",
    "initechCore",
    "ışıl",
    "İnitech",
]
STRUCTURED = [
    'password = "hunter2xyz"',
    "token: sk-ant-" + "q" * 28,
    "ahmet.yilmaz@globex.com.tr",
    "10.20.30.40",
    "+90 532 123 45 67",
    "TR33 0006 1005 1978 6457 8413 26",
    "10000000146",
    "4111 1111 1111 1111",
    "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0\n-----END PRIVATE KEY-----",
]
filler = st.text(
    alphabet=st.sampled_from(list("abcdeAZ019 _-./:\"'\n\r\tçğıİöşüÇĞŞ{}()=@+é")),
    max_size=12,
)
piece = st.one_of(filler, st.sampled_from(SURFACES), st.sampled_from(STRUCTURED))
texts = st.lists(piece, max_size=12).map("".join)


def no_preexisting_pseudonyms(t: Transformer, x: str) -> bool:
    f = fold(x)
    return not any(a in f for a in t.by_alias) and "mahlas_secret_" not in f


@SETTINGS
@given(texts)
def test_i1_only_spans_change_and_newlines_preserved(x: str) -> None:
    segs = make_transformer().forward_segments(x)
    assert "".join(o for o, _ in segs) == x
    for orig, repl in segs:
        if repl is not None:
            assert "\n" not in orig and "\r" not in orig
            assert "\n" not in repl and "\r" not in repl
    y = make_transformer().forward(x)
    assert y == "".join(o if r is None else r for o, r in segs)
    assert y.count("\n") == x.count("\n") and y.count("\r") == x.count("\r")


@SETTINGS
@given(texts)
def test_i2_round_trip_identity(x: str) -> None:
    t = make_transformer()
    assume(no_preexisting_pseudonyms(t, x))
    assert t.reverse(t.forward(x)) == x


GLUE = ["", " ", "\n", "-", ".", "_", "Client", "Service", "Tests", "Loan", "(", ")"]


@SETTINGS
@given(
    texts,
    st.lists(
        st.tuples(
            st.integers(0, 20),
            st.sampled_from(["lower", "upper", "title", "seen"]),
            st.sampled_from(GLUE),
            st.sampled_from(GLUE),
        ),
        max_size=6,
    ),
)
def test_i3_forward_reverse_is_stable_for_model_text(
    x: str, edits: list[tuple[int, str, str, str]]
) -> None:
    t = make_transformer()
    assume(no_preexisting_pseudonyms(t, x))
    y = t.forward(x)
    assume(all(len(v) == 1 for v in t.variants.values()))
    aliases = sorted(t.by_alias)
    seen = sorted(t.a2o)
    parts = [y]
    for i, style, left, right in edits:
        if style == "seen" and seen:
            a = seen[i % len(seen)]
        else:
            base = aliases[i % len(aliases)]
            a = {"lower": base, "upper": base.upper(), "title": base.capitalize()}.get(style, base)
        parts.append(f" {left}{a}{right} ")
    y2 = "".join(parts)
    assert t.forward(t.reverse(y2)) == y2


@SETTINGS
@given(st.lists(texts, min_size=1, max_size=4))
def test_i4_determinism(xs: list[str]) -> None:
    a, b = make_transformer(), make_transformer()
    assert [a.forward(x) for x in xs] == [b.forward(x) for x in xs]
    assert a.journal == b.journal


@SETTINGS
@given(texts, st.lists(st.integers(1, 9), min_size=1, max_size=40))
def test_i7_stream_reverse_any_chunking(x: str, cuts: list[int]) -> None:
    t = make_transformer()
    assume(no_preexisting_pseudonyms(t, x))
    y = t.forward(x)
    r = t.text_reverser()
    out, pos, i = [], 0, 0
    while pos < len(y):
        step = cuts[i % len(cuts)]
        out.append(r.feed(y[pos : pos + step]))
        pos += step
        i += 1
    out.append(r.flush())
    assert "".join(out) == t.reverse(y) == x


@SETTINGS
@given(texts)
def test_i6_forward_output_has_no_leaks(x: str) -> None:
    t = make_transformer()
    assume(no_preexisting_pseudonyms(t, x))
    assert t.leaks(t.forward(x)) == []


def test_i8_secret_values_not_in_reprs_or_journal() -> None:
    t = make_transformer()
    t.forward('password = "hunter2xyz" token sk-ant-' + "q" * 28)
    blob = repr(t.secrets) + repr(t.journal) + repr(vars(t).get("journal"))
    assert "hunter2xyz" not in blob and "q" * 28 not in blob
