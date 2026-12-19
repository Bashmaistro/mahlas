"""Choosing parts, asking for hidden ones, and leaving out background (ARCHITECTURE §10.5)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from mahlas.core.transform import Transformer
from mahlas.shadow.brief import drop_background
from mahlas.shadow.parts import choose_parts, split_wants
from mahlas.shadow.workspace import build_shadow
from tests.unit.test_partial import TEXT, shadow


class Model:
    name = model = "fake"

    def __init__(self, answer: Any) -> None:
        self.answer, self.calls = answer, 0

    async def complete_json(self, messages: Any, schema: Any, *, max_tokens: int) -> Any:
        self.calls += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer(schema) if callable(self.answer) else self.answer

    async def aclose(self) -> None: ...


def test_short_files_are_shown_whole_without_asking() -> None:
    m = Model(None)
    assert asyncio.run(choose_parts(m, "task", "a.ts", "x\n" * 20)) is None and m.calls == 0


def test_a_failing_model_shows_the_best_matches_not_the_whole_file() -> None:
    for answer in (RuntimeError("down"), {}, None):
        got = asyncio.run(choose_parts(Model(answer), "change step4_3", "a.ts", TEXT))
        assert got and sum(b - a for a, b in got) < len(TEXT.split("\n")) / 2
        shown = "\n".join("\n".join(TEXT.split("\n")[a:b]) for a, b in got)
        assert "step4_3" in shown


def test_requests_for_parts_and_files(tmp_path: Path, t: Transformer) -> None:
    sh, _ = shadow(tmp_path, t)
    first, second = sh.hidden_parts("a.ts")
    assert split_wants([f"a.ts: part {first}"], sh) == ([("a.ts", first, None)], [])
    assert split_wants(["a.ts"], sh)[0] == [("a.ts", first, None), ("a.ts", second, None)]
    ((rel, number, ranges),), files = split_wants(["a.ts: step8_2", "src/other.ts"], sh)
    assert (rel, number, files) == ("a.ts", second, ["src/other.ts"])
    assert ranges and sum(b - a for a, b in ranges) < 45
    assert split_wants(["a.ts: nothingLikeThis"], sh) == ([], [])


def test_a_request_is_only_tied_to_a_unique_file_name(tmp_path: Path, t: Transformer) -> None:
    for d in ("x", "y"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "index.ts").write_text(TEXT, encoding="utf-8")
    sh = build_shadow(tmp_path, t, ["x/index.ts", "y/index.ts"], tmp_path / ".mahlas" / "s")
    assert split_wants(["index.ts of the api"], sh) == ([], ["index.ts of the api"])


MESSAGE = "We are Globex and our investors like it. Add a total line.\nDo not touch the tests."


def test_background_is_left_out() -> None:
    task, dropped = asyncio.run(drop_background(Model({"s0": True}), MESSAGE))
    assert task == "Add a total line.\nDo not touch the tests."
    assert dropped == ["We are Globex and our investors like it."]


@pytest.mark.parametrize("answer", [RuntimeError("x"), None, {"s0": "yes"},
                                    {"s0": True, "s1": True, "s2": True}])  # fmt: skip
def test_the_task_is_kept_whole_when_in_doubt(answer: Any) -> None:
    assert asyncio.run(drop_background(Model(answer), MESSAGE)) == (MESSAGE, [])


def test_sentences_with_facts_are_never_dropped() -> None:
    msg = "The limit is 30. Look at src/a.py for this. Use total_sum here."
    assert asyncio.run(drop_background(Model(lambda s: {k: True for k in s["required"]}), msg)) == (
        msg, [])  # fmt: skip


def test_parallel_files_share_one_decision(tmp_path: Path) -> None:
    from mahlas.shadow.parts import parts_of

    def locale(word: str, extra: str = "") -> str:
        return f"export default {{\n{extra}" + "".join(
            f"  area{k}: {{\n" + "".join(f'    t{i}: "{word} {k} {i}",\n' for i in range(20)) + "  },\n"
            for k in range(8)
        ) + "};\n"  # fmt: skip

    (tmp_path / "en.ts").write_text(locale("word"), encoding="utf-8")
    (tmp_path / "tr.ts").write_text(locale("kelime", "  // x\n  one: 1,\n"), encoding="utf-8")
    (tmp_path / "code.ts").write_text(TEXT, encoding="utf-8")
    m = Model(None)
    task = "Add the text area5.total"
    got = asyncio.run(parts_of(m, task, tmp_path, ["en.ts", "tr.ts", "code.ts"]))
    assert m.calls == 2  # en (shared with tr) and code
    for name, word in (("en.ts", "word"), ("tr.ts", "kelime")):
        lines = (tmp_path / name).read_text(encoding="utf-8").split("\n")
        shown = "\n".join("\n".join(lines[a:b]) for a, b in got[name])
        assert f"{word} 5 3" in shown and f"{word} 1 3" not in shown
