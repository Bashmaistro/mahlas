"""Faults found by running a real task (docs/PROGRESS.md)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from mahlas.config import Config
from mahlas.core.transform import Transformer
from mahlas.discovery.vocabulary import get_vocabulary
from mahlas.engine import build_transformer, state_dir
from mahlas.proxy.anthropic.sse import serialize
from mahlas.proxy.anthropic.stream import SSEReverser
from mahlas.proxy.anthropic.walk import reverse_message
from mahlas.shadow import needs
from mahlas.shadow.parts import MAX_SHOWN, choose_parts, split_wants
from mahlas.shadow.select import find_needed, select_files
from mahlas.vault.store import Vault
from tests.unit.test_partial import TEXT, shadow
from tests.unit.test_parts import Model


@pytest.mark.parametrize("step", [1, 7, 10_000])
@pytest.mark.parametrize("stream", [True, False])
def test_claude_gets_its_own_new_words_back(tmp_path: Path, stream: bool, step: int) -> None:
    """In a shadow workspace tool calls pass unchanged, but their words are still learned. No
    word list is involved: the words are from any language, or made up."""
    vault = Vault(state_dir(tmp_path) / "vault.db")
    vault.set_terms([("kestrelon", "Kestrelon", "sensitive", "product", "manifest", 9)])
    vault.close()
    t, v = build_transformer(tmp_path, Config())
    alias = t.forward("Kestrelon")
    text = f'avant ton objectif, päivää, flurbit\n"{alias}"'
    assert "flurbit" not in t.forward("flurbit of the user") or not t.strict
    t, v2 = build_transformer(tmp_path, Config())
    call = {"type": "tool_use", "id": "t1", "name": "Edit", "input": {"new_string": text}}
    if stream:
        r = SSEReverser(t)
        r.reverse_tools = False
        raw = json.dumps(call["input"])
        events: list[dict[str, Any]] = [
            {"type": "content_block_start", "index": 0, "content_block": {**call, "input": {}}}
        ]
        for k in range(0, len(raw), step):
            delta = {"type": "input_json_delta", "partial_json": raw[k : k + step]}
            events.append({"type": "content_block_delta", "index": 0, "delta": delta})
        events.append({"type": "content_block_stop", "index": 0})
        data = b"".join(serialize(e["type"], e) for e in events)
        assert r.feed(data) == data  # passed on byte for byte
    else:
        msg = {"type": "message", "content": [call]}
        assert reverse_message(msg, t.reverse, tools=False) == msg
    assert t.forward(text) == text
    assert "Kestrelon" not in t.forward("Kestrelon")  # a known name is never learned as safe
    v.close()
    v2.close()


def test_a_project_name_that_is_a_foreign_word_stays_hidden(tmp_path: Path) -> None:
    vault = Vault(state_dir(tmp_path) / "vault.db")
    vault.set_terms([("objectif", "Objectif", "sensitive", "product", "manifest", 9)])
    vault.close()
    t, v = build_transformer(tmp_path, Config())
    assert "bjectif" not in t.forward("Objectif objectif")
    v.close()


def test_person_names_are_not_ordinary_words() -> None:
    vocab = get_vocabulary()
    assert not any(vocab.is_ordinary(n) for n in ("ayşe", "hüseyin", "kestrelon"))


def yes(schema: Any) -> Any:
    if "searches" in schema["properties"]:
        return {"searches": ["plan", "status", "globex"]}
    return {k: True for k in schema["required"]}


def test_documents_are_only_picked_by_name(tmp_path: Path) -> None:
    for name in ("STATUS.md", "plan.py", "notes.txt"):
        (tmp_path / name).write_text("globex plan status\n", encoding="utf-8")
    files = ["STATUS.md", "plan.py", "notes.txt"]
    needed = asyncio.run(find_needed(Model(yes), ["files about the plan"], tmp_path, files, set()))
    assert needed == ["plan.py"]
    got = asyncio.run(select_files(Model(yes), "Change the plan", tmp_path, files))
    assert got.paths == ["plan.py"]
    got = asyncio.run(select_files(Model(yes), "Update STATUS.md", tmp_path, files))
    assert set(got.paths) == {"plan.py", "STATUS.md"}


def test_a_model_that_wants_everything_gets_a_few_pieces() -> None:
    text = TEXT + TEXT.replace("step", "walk").replace("part", "role")
    got = asyncio.run(choose_parts(Model(yes), "change step4_3", "a.ts", text))
    assert got and 1 < len(got) <= MAX_SHOWN
    assert any("step4_3" in "\n".join(text.split("\n")[a:b]) for a, b in got)


def test_a_part_asked_for_only_in_the_answer_is_found(tmp_path: Path, t: Transformer) -> None:
    sh, _ = shadow(tmp_path, t)
    number = next(iter(sh.hidden_parts("a.ts")))
    reply = f"I need more:\n- `a.ts: part {number}`: the list.\nPart 99 of a.ts is not needed."
    wanted = needs.take(sh, t, reply)
    assert wanted == [f"a.ts: part {number}"]
    assert split_wants(wanted, sh) == ([("a.ts", number, None)], [])
    (sh.work / needs.FILE).write_text(f"b.ts\na.ts: part {number}\n", encoding="utf-8")
    assert needs.take(sh, t, reply) == ["b.ts", f"a.ts: part {number}"]
    assert needs.take(sh, t, "All done, see a.ts. It has three parts.") == []
