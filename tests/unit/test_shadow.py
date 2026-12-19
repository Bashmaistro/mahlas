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


def test_selection_searches_then_decides_per_file_with_original_names(proj: Path) -> None:
    m = FakeModel([{"searches": ["globex total"]}, {"f0": True, "f99": True}])
    sel = asyncio.run(select_files(m, "fix globex_total", proj, list(REAL)))
    assert sel.paths == ["globex_billing.py"]
    prompt = " ".join(x["content"] for x in m.calls[1])
    assert "globex_total" in prompt  # symbols of the candidates are in the local prompt


def test_selection_fails_closed_without_a_usable_answer(proj: Path) -> None:
    found = {"searches": ["globex"]}
    for answers in ([{"searches": []}], [{"searches": ["zzzz"]}], [{"x": 1}], [RuntimeError("down")],
                    [found, {}], [found, {"f0": "yes"}], [found, RuntimeError("down")]):  # fmt: skip
        with pytest.raises(SelectionError):
            asyncio.run(select_files(FakeModel(list(answers)), "task", proj, list(REAL)))


def test_selection_is_capped(proj: Path) -> None:
    (proj / "a.py").write_text("globex = 1\n", encoding="utf-8")
    (proj / "b.py").write_text("globex = 2\n", encoding="utf-8")
    files = [*REAL, "a.py", "b.py"]
    m = FakeModel([{"searches": ["globex"]}, {f"f{i}": True for i in range(len(files))}])
    sel = asyncio.run(select_files(m, "everything", proj, files, max_files=2))
    assert len(sel.paths) == 2


def test_ranking_prefers_rare_and_path_matches() -> None:
    from mahlas.shadow.select import rank

    texts = {f"src/x{i}.ts": "screen" for i in range(8)}
    texts |= {"src/ProfileScreen.ts": "screen", "src/other.ts": "screen profile"}
    assert rank(["Profile screen"], texts)[:2] == ["src/ProfileScreen.ts", "src/other.ts"]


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


# ------------------------------------------------- one shadow for a whole conversation


def _edit(sh: Any, real: str, old: str, new: str) -> None:
    key = next(k for k, v in sh.manifest.items() if v["real"] == real)
    f = sh.work / key
    f.write_text(f.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")


def test_add_files_later_and_never_twice(proj: Path, t: Transformer) -> None:
    sh = build_shadow(proj, t, ["notes.txt"], proj / ".mahlas" / "shadow")
    sh.add_files(t, ["pkg/initech_api.py", "notes.txt"])
    assert sorted(v["real"] for v in sh.manifest.values()) == ["notes.txt", "pkg/initech_api.py"]
    assert sh.skipped == []


def test_untouched_files_follow_the_real_file_but_edited_ones_do_not(
    proj: Path, t: Transformer
) -> None:
    sh = build_shadow(proj, t, ["notes.txt", "pkg/initech_api.py"], proj / ".mahlas" / "shadow")
    _edit(sh, "pkg/initech_api.py", "run", "go")  # edited in the shadow
    (proj / "notes.txt").write_bytes(b"new text by the user\n")
    (proj / "pkg" / "initech_api.py").write_bytes(b"also changed by the user\n")
    sh.add_files(t, [])  # a new message arrives
    notes_key = next(k for k, v in sh.manifest.items() if v["real"] == "notes.txt")
    assert (sh.work / notes_key).read_text(encoding="utf-8") == "new text by the user\n"
    assert plan_changes(sh, t)[0].kind == "conflict"  # the edited one is still a conflict
    assert [c.real for c in plan_changes(sh, t)] == ["pkg/initech_api.py"]


def test_after_applying_the_next_plan_holds_only_new_edits(proj: Path, t: Transformer) -> None:
    sh = build_shadow(proj, t, list(REAL), proj / ".mahlas" / "shadow")
    _edit(sh, "globex_billing.py", "a + b", "a + b + 1")
    new_name = t.forward("initech_extra") + ".py"
    (sh.work / new_name).write_text("X = 1\n", encoding="utf-8")
    gone = next(k for k, v in sh.manifest.items() if v["real"] == "notes.txt")
    (sh.work / gone).unlink()
    plan = plan_changes(sh, t)
    done = apply_changes(proj, plan, sh, allow_delete=True)
    sh.rebase(plan, done)
    assert plan_changes(sh, t) == []
    assert "notes.txt" not in [v["real"] for v in sh.manifest.values()]
    assert "initech_extra.py" in [v["real"] for v in sh.manifest.values()]
    _edit(sh, "globex_billing.py", "a + b + 1", "a + b + 2")
    (c,) = plan_changes(sh, t)
    assert c.kind == "modify"
    apply_changes(proj, [c], sh)
    assert "return a + b + 2" in (proj / "globex_billing.py").read_text(encoding="utf-8")


def test_a_skipped_conflict_stays_pending_after_rebase(proj: Path, t: Transformer) -> None:
    sh = build_shadow(proj, t, ["notes.txt"], proj / ".mahlas" / "shadow")
    _edit(sh, "notes.txt", "friday", "monday")
    (proj / "notes.txt").write_bytes(b"user was faster\n")
    plan = plan_changes(sh, t)
    sh.rebase(plan, apply_changes(proj, plan, sh))
    assert [c.kind for c in plan_changes(sh, t)] == ["conflict"]


# ------------------------------------------------- the brief


def test_first_message_is_sent_as_written_without_asking_the_model() -> None:
    from mahlas.shadow.brief import write_brief

    m = FakeModel([])
    assert (
        asyncio.run(write_brief(m, [], "fix `total` in pricing.py")) == "fix `total` in pricing.py"
    )
    assert m.calls == []


def test_a_faithful_brief_replaces_the_message_and_history_reaches_the_prompt() -> None:
    from mahlas.shadow.brief import Turn, write_brief

    m = FakeModel([{"task": "Apply the same 5% discount to nucleus_total in pricing.py."}])
    turns = [Turn("add a 5% discount function", "Added apply_discount", ["pricing.py"])]
    out = asyncio.run(write_brief(m, turns, "do the same for nucleus_total, 5%"))
    assert out == "Apply the same 5% discount to nucleus_total in pricing.py."
    sent = " ".join(x["content"] for x in m.calls[0])
    assert "apply_discount" in sent and "pricing.py" in sent and "nucleus_total" in sent


def test_a_brief_that_drops_something_is_not_trusted() -> None:
    from mahlas.shadow.brief import Turn, write_brief

    m = FakeModel([{"task": "Apply the discount to the totals function."}])
    out = asyncio.run(write_brief(m, [Turn("x", "y")], "use 7 percent in `nucleus_total`"))
    assert out.startswith("use 7 percent in `nucleus_total`")  # the user's words win
    assert "Context note" in out


def test_model_trouble_falls_back_to_the_users_words() -> None:
    from mahlas.shadow.brief import Turn, write_brief

    for answer in (RuntimeError("down"), {"task": ""}, {"nope": 1}, {"task": "short"}):
        got = asyncio.run(
            write_brief(FakeModel([answer]), [Turn("a", "b")], "do it again, 3 times")
        )
        assert got == "do it again, 3 times"


# ------------------------------------------------- Claude asks for missing files


def test_needed_files_are_read_with_real_names_and_removed(proj: Path, t: Transformer) -> None:
    from mahlas.shadow import needs

    sh = build_shadow(proj, t, ["globex_billing.py"], proj / ".mahlas" / "shadow")
    assert needs.take(sh, t) == []
    (sh.work / needs.FILE).write_text(t.forward("src/globex_tax.py") + "\n\n", encoding="utf-8")
    assert needs.take(sh, t) == ["src/globex_tax.py"]
    assert plan_changes(sh, t) == []  # the request itself is never proposed as a project file


def test_find_needed_skips_files_already_there(proj: Path) -> None:
    from mahlas.shadow.select import find_needed

    m = FakeModel([{"f0": True}])
    (proj / "globex_tax.py").write_text("globex = 1\n", encoding="utf-8")
    files = [*REAL, "globex_tax.py"]
    got = asyncio.run(find_needed(m, ["globex_tax"], proj, files, set(REAL)))
    assert got == ["globex_tax.py"]
    assert asyncio.run(find_needed(FakeModel([]), ["zzz"], proj, files, set())) == []


@pytest.mark.parametrize(
    "rel",
    ["start.env", "deploy/.env.production", "x-firebase-adminsdk-1.json", "certs/push.p8",
     "android/google-services.json", "ios/GoogleService-Info.plist", "config/secrets.yaml"],
)  # fmt: skip
def test_credential_files_are_never_picked(proj: Path, rel: str) -> None:
    from mahlas.shadow.select import find_needed

    (proj / rel).parent.mkdir(parents=True, exist_ok=True)
    (proj / rel).write_text("globex", encoding="utf-8")
    assert asyncio.run(find_needed(FakeModel([]), ["globex"], proj, [rel], set())) == []
    with pytest.raises(SelectionError):
        found = {"searches": ["globex"]}
        asyncio.run(select_files(FakeModel([found]), "globex", proj, [rel]))


def test_claude_continues_after_asking_for_files(proj: Path, t: Transformer) -> None:
    import queue
    from types import SimpleNamespace

    from mahlas.shadow import needs
    from mahlas.ui.app import App

    sh = build_shadow(proj, t, [], proj / ".mahlas" / "shadow")
    runs: list[tuple[str, str | None, bool]] = []

    def run(
        msg: str, cwd: Path, url: Any, session: str | None, *, edits: bool, shell: bool = True
    ) -> tuple[str, str]:
        runs.append((msg, session, shell))
        if len(runs) == 1:
            (sh.work / needs.FILE).write_text("globex_billing.py", encoding="utf-8")
        return "s1", ""

    def add(project: Path, shadow: Any, tr: Any, wanted: list[str]) -> tuple[list[str], list[str]]:
        shadow.add_files(tr, wanted)
        return wanted, []

    ui = SimpleNamespace(
        engine=SimpleNamespace(pipeline=SimpleNamespace(t=t)), events=queue.Queue(),
        _run_claude=run, _add_needed=add, _shown=App._shown,
    )  # fmt: skip
    App._run_in_shadow(ui, "task", proj, sh, None)  # type: ignore[arg-type]
    assert [(s, shell) for _, s, shell in runs] == [(None, False), ("s1", False)]
    assert "globex" not in runs[1][0]  # the follow-up names no file
    assert sh.manifest_real() == ["globex_billing.py"]
