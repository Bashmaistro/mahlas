"""Incremental tool-JSON reverse equals whole-document reverse, for any fragmentation."""

from __future__ import annotations

import json
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from mahlas.core.jsonstream import JsonStreamReverser
from mahlas.proxy.anthropic.walk import deep_all
from tests.conftest import make_transformer

T = make_transformer()
SEED = T.forward('Globex KASIRGA Initech ahmet@globex.com 10.20.30.40 password = "q\\\\u\\"9zz"')
ALIASES = sorted(T.a2o) + sorted(T.fake_f2o) + list(T.secrets.placeholders())

text = st.lists(
    st.one_of(st.sampled_from(ALIASES), st.text(alphabet='ab "\\\n\tçİ🙂 /', max_size=6)),
    max_size=6,
).map("".join)
values = st.recursive(
    st.one_of(st.none(), st.booleans(), st.integers(), text),
    lambda inner: st.one_of(
        st.lists(inner, max_size=4),
        st.dictionaries(st.one_of(text, st.sampled_from(ALIASES)), inner, max_size=4),
    ),
    max_leaves=12,
)


@settings(
    max_examples=int(__import__("os").environ.get("MAHLAS_EXAMPLES", "400")),
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
@given(values, st.booleans(), st.lists(st.integers(1, 7), min_size=1, max_size=20))
def test_any_fragmentation(value: Any, ascii_only: bool, cuts: list[int]) -> None:
    doc = json.dumps({"input": value}, ensure_ascii=ascii_only)
    r = JsonStreamReverser(T)
    out, pos, k = [], 0, 0
    while pos < len(doc):
        n = cuts[k % len(cuts)]
        out.append(r.feed(doc[pos : pos + n]))
        pos += n
        k += 1
    out.append(r.close())
    got = json.loads("".join(out))
    assert got == deep_all({"input": value}, T.reverse)


def test_keys_are_never_changed_and_values_are() -> None:
    alias = sorted(T.a2o)[0]
    doc = json.dumps({alias: alias, "list": [alias, {"k": alias}]})
    r = JsonStreamReverser(T)
    out = "".join(r.feed(ch) for ch in doc) + r.close()
    got = json.loads(out)
    original = T.a2o[alias]
    assert got == {alias: original, "list": [original, {"k": original}]}


def test_streams_before_the_end() -> None:
    doc = json.dumps({"content": "x" * 50 + " end"})
    r = JsonStreamReverser(T)
    first = r.feed(doc[:30])
    assert first.startswith('{"content": "x')  # output arrives before the document is complete
