"""Property: applying a shadow edit gives the same file as reversing the whole edited shadow."""

from __future__ import annotations

import tempfile
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from mahlas.shadow.workspace import apply_changes, build_shadow, plan_changes
from tests.conftest import make_transformer

WORDS = ["Globex", "kasırga", "INITECH", "Işıl", "total", "x = 1", "pi edpiper", "mesa_sku", "end"]
line = st.lists(st.sampled_from(WORDS), min_size=0, max_size=4).map(" ".join)
edits = st.lists(
    st.tuples(st.integers(0, 6), st.sampled_from(["set", "del", "ins"]), line), max_size=5
)


@settings(max_examples=60, deadline=None)
@given(st.lists(line, min_size=1, max_size=6), edits)
def test_hunks_equal_whole_file_reverse(lines: list[str], ops: list[tuple[int, str, str]]) -> None:
    t = make_transformer()
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        text = "\n".join(lines) + "\n"
        (root / "f.txt").write_text(text, encoding="utf-8", newline="")
        sh = build_shadow(root, t, ["f.txt"], root / ".mahlas" / "shadow")
        key = next(iter(sh.manifest))
        cur = (sh.work / key).read_text(encoding="utf-8").split("\n")
        for i, kind, new in ops:
            i = min(i, len(cur) - 1)
            fwd = t.forward(new)
            if kind == "set":
                cur[i] = fwd
            elif kind == "ins":
                cur.insert(i, fwd)
            elif len(cur) > 1:
                del cur[i]
        edited = "\n".join(cur)
        (sh.work / key).write_text(edited, encoding="utf-8", newline="")
        changes = plan_changes(sh, t)
        apply_changes(root, changes, sh)
        got = (root / "f.txt").read_bytes().decode("utf-8")
        assert got == t.reverse(edited)
