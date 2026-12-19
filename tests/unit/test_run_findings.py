"""Faults found by running a real task (docs/PROGRESS.md)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from mahlas.config import Config
from mahlas.discovery.vocabulary import get_vocabulary
from mahlas.engine import build_transformer, state_dir
from mahlas.shadow.parts import MAX_SHOWN, choose_parts
from mahlas.shadow.select import find_needed, select_files
from mahlas.vault.store import Vault
from tests.unit.test_partial import TEXT
from tests.unit.test_parts import Model


def test_words_of_a_translation_are_not_hidden(tmp_path: Path) -> None:
    cfg = Config()
    assert cfg.policy.mode == "strict"
    t, v = build_transformer(tmp_path, cfg)
    text = "Plus que 3 jours avant ton objectif. Noch Tage bis zum Ziel. Kestrelon"
    sent = t.forward(text)
    v.close()
    assert sent.startswith("Plus que 3 jours avant ton objectif. Noch Tage bis zum Ziel. ")
    assert "Kestrelon" not in sent and t.reverse(sent) == text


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
