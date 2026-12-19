"""Showing only parts of a file (ARCHITECTURE §10.5)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mahlas.core.transform import Transformer
from mahlas.shadow import partial
from mahlas.shadow.workspace import apply_changes, build_shadow, plan_changes

HEAD = "import { x } from 'globex';\n\n"
BODY = "".join(
    f"/** Globex plan {k}. */\nexport function part{k}() {{\n"
    + "".join(f"    step{k}_{i}();\n" for i in range(12))
    + "}\n\n"
    for k in range(10)
)
TEXT = HEAD + BODY


def at(text: str, needle: str) -> int:
    return next(i for i, x in enumerate(text.split("\n")) if needle in x)


def shadow(root: Path, t: Transformer, text: str = TEXT, **kw: Any) -> tuple[Any, Path]:
    (root / "a.ts").write_bytes(text.encode())
    sh = build_shadow(root, t, [], root / ".mahlas" / "shadow", **kw)
    a = at(text.replace("\r", ""), "function part4")
    sh.add_files(t, ["a.ts"], {"a.ts": [(a, a + 14)]})
    return sh, sh.work / "a.ts"


def test_only_the_needed_part_is_written(tmp_path: Path, t: Transformer) -> None:
    sh, f = shadow(tmp_path, t, hide_comments=True)
    seen = f.read_text(encoding="utf-8")
    assert "step4_3" in seen and "import {" in seen
    assert "step3_" not in seen and "step5_" not in seen and "plan" not in seen
    assert len(sh.hidden_parts("a.ts")) == 2
    assert plan_changes(sh, t) == []


def test_an_edit_keeps_hidden_parts_and_comments(tmp_path: Path, t: Transformer) -> None:
    sh, f = shadow(tmp_path, t, hide_comments=True)
    f.write_text(
        f.read_text(encoding="utf-8").replace("step4_3();", "changed();\n    added();"),
        encoding="utf-8", newline="",
    )  # fmt: skip
    changes = plan_changes(sh, t)
    done = apply_changes(tmp_path, changes, sh)
    want = TEXT.replace("step4_3();", "changed();\n    added();")
    assert (tmp_path / "a.ts").read_bytes().decode() == want
    sh.rebase(changes, done)
    assert plan_changes(sh, t) == []
    # A second edit after the first was applied lands in the right place too.
    f.write_text(f.read_text(encoding="utf-8").replace("step4_9", "later"), "utf-8", newline="")
    apply_changes(tmp_path, plan_changes(sh, t), sh)
    assert (tmp_path / "a.ts").read_bytes().decode() == want.replace("step4_9", "later")


def test_crlf_files_keep_their_line_ends(tmp_path: Path, t: Transformer) -> None:
    text = TEXT.replace("\n", "\r\n")
    sh, f = shadow(tmp_path, t, text)
    f.write_bytes(f.read_bytes().replace(b"step4_3();", b"changed();\r\n    added();"))
    apply_changes(tmp_path, plan_changes(sh, t), sh)
    want = text.replace("step4_3();", "changed();\r\n    added();")
    assert (tmp_path / "a.ts").read_bytes().decode() == want


@pytest.mark.parametrize("how", ["delete", "edit", "copy"])
def test_touching_a_hidden_part_is_a_conflict(tmp_path: Path, t: Transformer, how: str) -> None:
    sh, f = shadow(tmp_path, t)
    lines = f.read_text(encoding="utf-8").split("\n")
    i = next(i for i, x in enumerate(lines) if partial.MARKER.match(x))
    if how == "delete":
        del lines[i]
    elif how == "edit":
        lines[i] = "// " + lines[i]
    else:
        lines.insert(i, lines[i])
    f.write_text("\n".join(lines), encoding="utf-8", newline="")
    (change,) = plan_changes(sh, t)
    assert change.kind == "conflict"
    assert apply_changes(tmp_path, [change], sh) == []


def test_reveal_keeps_edits(tmp_path: Path, t: Transformer) -> None:
    sh, f = shadow(tmp_path, t)
    f.write_text(f.read_text(encoding="utf-8").replace("step4_3", "changed"), "utf-8", newline="")
    number, (a, _) = next(iter(sh.hidden_parts("a.ts").items()))
    assert sh.reveal(t, "a.ts", number, [(a, a + 5)])
    assert len(sh.hidden_parts("a.ts")) == 2
    for n in list(sh.hidden_parts("a.ts")):
        assert sh.reveal(t, "a.ts", n)
    assert sh.hidden_parts("a.ts") == {}
    assert not sh.reveal(t, "a.ts", 99)
    apply_changes(tmp_path, plan_changes(sh, t), sh)
    assert (tmp_path / "a.ts").read_bytes().decode() == TEXT.replace("step4_3", "changed")


def test_never_files_stay_out(tmp_path: Path, t: Transformer) -> None:
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "secret.py").write_text("x = 1\n")
    (tmp_path / "ok.py").write_text("x = 1\n")
    for pattern in ("core/*", "core", "*/secret.py"):
        sh = build_shadow(
            tmp_path, t, ["core/secret.py", "ok.py"], tmp_path / ".mahlas" / "shadow",
            never=[pattern],
        )  # fmt: skip
        assert sh.manifest_real() == ["ok.py"]


def test_comments_that_do_something_stay() -> None:
    lines = ["// why", "// eslint-disable-next-line", "/* a", "b */", "x(); // c", "/* d */ y();",
             "{/* jsx */}", "/* open"]  # fmt: skip
    assert partial.comment_lines("a.tsx", lines) == {0, 2, 3, 6}
    assert partial.comment_lines("a.py", ["# why", "#!/bin/sh", "x  # c", "# noqa"]) == {0}
    assert partial.comment_lines("a.md", ["# Title"]) == set()


def test_blocks_cover_the_file_once() -> None:
    lines = TEXT.split("\n")
    got = partial.blocks(lines)
    assert got[0][0] == 0 and got[-1][1] == len(lines)
    assert all(a[1] == b[0] for a, b in zip(got, got[1:], strict=False))
