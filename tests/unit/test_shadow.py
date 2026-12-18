"""Shadow workspace: build, plan and apply (ARCHITECTURE §10.5)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from mahlas.core.transform import Transformer
from mahlas.shadow.select import SelectionError, select_files
from mahlas.shadow.workspace import apply_changes, build_shadow, plan_changes
from tests.conftest import make_transformer

REAL = {
    "globex_billing.py": 'KEY = "AKIAABCDEFGHIJKLMNOP"\n\n\ndef globex_total(a, b):\n    return a + b\n\n\nNAME = "Globex"\n',
    "notes.txt": "Kasırga ships on friday\r\nask Işıl\r\n",
    "pkg/initech_api.py": "def run():\n    return 'Initech'\n",
}


@pytest.fixture
def proj(tmp_path: Path) -> Path:
    for rel, text in REAL.items():
        f = tmp_path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(text.encode())
    return tmp_path


def shadow_files(sh: Any) -> dict[str, str]:
    return {p.relative_to(sh.work).as_posix(): p.read_text(encoding="utf-8")
            for p in sh.work.rglob("*") if p.is_file()}  # fmt: skip


def test_build_hides_names_in_paths_and_content_and_round_trips(proj: Path, t: Transformer) -> None:
    sh = build_shadow(proj, t, list(REAL), proj / ".mahlas" / "shadow")
    assert sh.skipped == []
    seen = shadow_files(sh)
    blob = "\n".join([*seen, *seen.values()]).lower()
    for word in ("globex", "kasırga", "initech", "işıl", "akiaabcdefghijklmnop"):
        assert word not in blob
    # same number of lines per file, and nothing changes when nothing was edited
    for rel, text in REAL.items():
        shadow_rel = next(k for k, v in sh.manifest.items() if v["real"] == rel)
        assert seen[shadow_rel].count("\n") == text.count("\n")
    assert plan_changes(sh, t) == []


def test_edit_in_shadow_lands_in_real_files_with_real_names(proj: Path, t: Transformer) -> None:
    sh = build_shadow(proj, t, list(REAL), proj / ".mahlas" / "shadow")
    key = next(k for k, v in sh.manifest.items() if v["real"] == "globex_billing.py")
    f = sh.work / key
    text = f.read_text(encoding="utf-8")
    alias = t.forward("globex_total")
    assert alias in text
    f.write_text(text.replace("a + b", "a + b + 1"), encoding="utf-8")
    changes = plan_changes(sh, t)
    assert [(c.kind, c.real) for c in changes] == [("modify", "globex_billing.py")]
    apply_changes(proj, changes, sh)
    new = (proj / "globex_billing.py").read_text(encoding="utf-8")
    assert "return a + b + 1" in new
    assert 'KEY = "AKIAABCDEFGHIJKLMNOP"' in new  # untouched lines are never rewritten
    assert "def globex_total(a, b):" in new
    assert (proj / "notes.txt").read_bytes() == REAL["notes.txt"].encode()  # CRLF kept


def test_new_names_claude_invents_pass_through_and_old_names_map_back(
    proj: Path, t: Transformer
) -> None:
    sh = build_shadow(proj, t, ["pkg/initech_api.py"], proj / ".mahlas" / "shadow")
    key = next(iter(sh.manifest))
    f = sh.work / key
    alias = t.forward("Initech")
    f.write_text(f.read_text(encoding="utf-8") + f"\ndef helper():\n    return '{alias}'\n",
                 encoding="utf-8")  # fmt: skip
    (changes,) = plan_changes(sh, t)
    assert "def helper():" in changes.new_text
    assert "return 'Initech'" in changes.new_text and alias not in changes.new_text


def test_created_and_deleted_files(proj: Path, t: Transformer) -> None:
    sh = build_shadow(proj, t, ["notes.txt", "pkg/initech_api.py"], proj / ".mahlas" / "shadow")
    new_name = t.forward("initech_extra") + ".py"
    (sh.work / new_name).write_text(f"X = '{t.forward('Globex')}'\n", encoding="utf-8")
    gone = next(k for k, v in sh.manifest.items() if v["real"] == "notes.txt")
    (sh.work / gone).unlink()
    changes = {c.real: c for c in plan_changes(sh, t)}
    assert changes["initech_extra.py"].kind == "create"
    assert changes["initech_extra.py"].new_text == "X = 'Globex'\n"
    assert changes["notes.txt"].kind == "delete"
    apply_changes(proj, list(changes.values()), sh)
    assert (proj / "notes.txt").exists()  # deleting needs allow_delete
    apply_changes(proj, list(changes.values()), sh, allow_delete=True)
    assert not (proj / "notes.txt").exists()
    assert (proj / "initech_extra.py").read_text(encoding="utf-8") == "X = 'Globex'\n"


def test_real_file_changed_meanwhile_is_a_conflict_and_is_not_touched(
    proj: Path, t: Transformer
) -> None:
    sh = build_shadow(proj, t, ["pkg/initech_api.py"], proj / ".mahlas" / "shadow")
    key = next(iter(sh.manifest))
    f = sh.work / key
    f.write_text(f.read_text(encoding="utf-8").replace("return", "yield"), encoding="utf-8")
    (proj / "pkg" / "initech_api.py").write_text("changed by the user\n", encoding="utf-8")
    (c,) = plan_changes(sh, t)
    assert c.kind == "conflict" and "changed" in c.reason
    apply_changes(proj, [c], sh)
    assert (proj / "pkg" / "initech_api.py").read_text(encoding="utf-8") == "changed by the user\n"


def test_a_placeholder_that_cannot_be_restored_is_never_written(proj: Path) -> None:
    t1 = make_transformer()
    sh = build_shadow(proj, t1, ["globex_billing.py"], proj / ".mahlas" / "shadow")
    key = next(iter(sh.manifest))
    f = sh.work / key
    ph = next(iter(t1.secrets.placeholders()))
    f.write_text(f.read_text(encoding="utf-8") + f"\nOTHER = '{ph}'\n", encoding="utf-8")
    fresh = make_transformer()  # a new process: secret values are gone (never on disk)
    (c,) = plan_changes(sh, fresh)
    assert c.kind == "conflict" and "placeholder" in c.reason
    apply_changes(proj, [c], sh)
    assert "OTHER" not in (proj / "globex_billing.py").read_text(encoding="utf-8")


def test_binary_and_non_round_tripping_files_are_left_out(proj: Path, t: Transformer) -> None:
    (proj / "blob.bin").write_bytes(b"\xff\xfe\x00\x01")
    sh = build_shadow(proj, t, ["blob.bin", "notes.txt", "missing.py"], proj / ".mahlas" / "shadow")
    assert {s[0] for s in sh.skipped} == {"blob.bin", "missing.py"}
    assert [v["real"] for v in sh.manifest.values()] == ["notes.txt"]


def test_paths_outside_the_project_are_refused(proj: Path, t: Transformer) -> None:
    sh = build_shadow(proj, t, ["../outside.txt", "/etc/passwd"], proj / ".mahlas" / "shadow")
    assert sh.manifest == {} and len(sh.skipped) == 2


# ---------------------------------------------------------------- selection


class FakeModel:
    name, model = "fake", "fake"

    def __init__(self, answers: list[Any]) -> None:
        self.answers, self.calls = answers, []

    async def complete_json(self, messages: Any, schema: Any, *, max_tokens: int) -> Any:
        self.calls.append(messages)
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a

    async def aclose(self) -> None:
        pass


def test_selection_keeps_only_known_paths_and_asks_the_model_with_original_names(
    proj: Path,
) -> None:
    m = FakeModel([{"files": [{"path": "globex_billing.py", "reason": "total"},
                              {"path": "does/not/exist.py", "reason": "x"}]}])  # fmt: skip
    sel = asyncio.run(select_files(m, "fix globex_total", proj, list(REAL)))
    assert sel.paths == ["globex_billing.py"]
    prompt = " ".join(x["content"] for x in m.calls[0])
    assert "globex_total" in prompt  # symbols of the index are in the local prompt


def test_selection_fails_closed_without_a_usable_answer(proj: Path) -> None:
    for answer in ({"files": []}, {"files": [{"path": "nope.py", "reason": ""}]}, {"x": 1},
                   RuntimeError("down")):  # fmt: skip
        with pytest.raises(SelectionError):
            asyncio.run(select_files(FakeModel([answer]), "task", proj, list(REAL)))


def test_selection_is_capped(proj: Path) -> None:
    m = FakeModel([{"files": [{"path": p, "reason": ""} for p in REAL]}])
    sel = asyncio.run(select_files(m, "everything", proj, list(REAL), max_files=2))
    assert len(sel.paths) == 2


# ------------------------------------------------- proxy: tool calls stay as the model wrote them


def _sse(*events: dict[str, Any]) -> bytes:
    return b"".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in events)


def test_shadow_mode_reverses_text_but_not_tool_calls(t: Transformer) -> None:
    from mahlas.proxy.anthropic.stream import SSEReverser

    alias = t.forward("Globex")
    events = [
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": f"{alias} ok"}},
        {"type": "content_block_stop", "index": 0},
        {"type": "content_block_start", "index": 1, "content_block": {"type": "tool_use", "id": "t", "name": "Read", "input": {}}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": f'{{"file_path": "{alias}/a.py"}}'}},
        {"type": "content_block_stop", "index": 1},
    ]  # fmt: skip
    for reverse_tools in (True, False):
        r = SSEReverser(t)
        r.reverse_tools = reverse_tools
        out = (r.feed(_sse(*events)) + r.close()).decode()
        texts = [
            json.loads(line[6:])["delta"].get("text", "")
            for line in out.splitlines()
            if line.startswith("data: ") and '"text_delta"' in line
        ]
        assert "".join(texts) == "Globex ok"  # text is always readable for the user
        assert (f"{alias}/a.py" in out) is (not reverse_tools)
