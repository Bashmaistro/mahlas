"""Property: whatever is hidden survives any edit of the shown lines, in place."""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from mahlas.shadow import partial

ranges = st.lists(st.tuples(st.integers(0, 130), st.integers(1, 15)), max_size=4)
edits = st.lists(st.tuples(st.integers(0, 200), st.sampled_from(["set", "del", "ins"])), max_size=8)
comment = st.lists(st.integers(0, 130), max_size=25)


@settings(max_examples=300, deadline=None)
@given(st.integers(80, 130), ranges, comment, edits)
def test_hidden_lines_survive(
    n: int, shown: list[tuple[int, int]], comments: list[int], ops: list[tuple[int, str]]
) -> None:
    real = [f"// c{i}" if i in comments else f"{'  ' * (i % 3)}line {i}" for i in range(n)]
    spans = partial.spans_for("a.ts", real, [(a, a + k) for a, k in shown], True)
    # Every real line is shown, behind a marker, or a comment.
    covered = {i for a, b in spans for i in range(a, b)}
    assert all(i in covered or real[i].startswith("// c") for i in range(n))
    base = partial.render(real, spans).split("\n")
    visible = {a for a, b in spans if b - a == 1}
    cur = list(base)
    for k, (i, kind) in enumerate(ops):
        i %= len(cur)
        if kind == "ins":
            cur.insert(i, f"new {k}")
        elif not partial.MARKER.match(cur[i]):
            if kind == "set":
                cur[i] = f"new {k}"
            elif len(cur) > 1:
                del cur[i]
    out, new_spans = partial.splice(real, base, cur, spans, lambda s: s)
    # Hidden lines: all there, in order.
    hidden = [x for i, x in enumerate(real) if i not in visible]
    kept = set(hidden)
    assert [x for x in out if x in kept] == hidden
    # Shown lines: exactly what the editor left.
    assert [x for x in out if x not in kept] == [x for x in cur if not partial.MARKER.match(x)]
    # The new spans describe the edited file.
    assert len(new_spans) == len(cur)
    for (a, b), line in zip(new_spans, cur, strict=True):
        assert (b - a > 1) if partial.MARKER.match(line) else out[a] == line
    if cur == base:
        assert out == real
