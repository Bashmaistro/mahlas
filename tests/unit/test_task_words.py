"""Words of the user's message that the project does not know (ARCHITECTURE §10.5)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from mahlas.config import Config
from mahlas.core.transform import Transformer
from mahlas.engine import build_transformer, state_dir
from mahlas.shadow.words import release_words
from mahlas.vault.store import Vault

TASK = "Kayıtlar ardışık bölümlere ayrılsın, zubrola tarafı etkilenmesin."


class Model:
    """``hide``: sensitive for the classifier; ``unsure``: safe, but doubtful; ``names``: the
    answer to "which words name somebody" (None: no valid answer)."""

    name, model = "fake", "m"

    def __init__(
        self,
        hide: tuple[str, ...] = (),
        unsure: tuple[str, ...] = (),
        names: list[str] | None = [],  # noqa: B006
    ) -> None:
        self.hide, self.unsure, self.names = hide, unsure, names
        self.asked: list[str] = []
        self.seen = ""

    async def complete_json(self, messages: Any, schema: Any, *, max_tokens: int) -> Any:
        self.seen += messages[-1]["content"]
        if "names" in schema["properties"]:
            return {"names": self.names}
        terms = [x["term"] for x in json.loads(messages[-1]["content"])]
        self.asked += terms
        return {
            "results": [
                {
                    "term": x,
                    "category": "other",
                    "sensitive": x in self.hide,
                    "confidence": 0.3 if x in self.unsure else 0.95,
                }
                for x in terms
            ]
        }

    async def aclose(self) -> None: ...


class Broken(Model):
    async def complete_json(self, messages: Any, schema: Any, *, max_tokens: int) -> Any:
        raise RuntimeError("down")


def project(tmp_path: Path, *rows: tuple[str, str, str, str, str, int]) -> Transformer:
    vault = Vault(state_dir(tmp_path) / "vault.db")
    vault.set_terms(list(rows))
    vault.close()
    t, v = build_transformer(tmp_path, Config())
    v.close()
    return t


async def test_ordinary_words_reach_claude_and_names_do_not(tmp_path: Path) -> None:
    t = project(tmp_path)
    await release_words(Model(hide=("zubrola",)), t, tmp_path, TASK, Config())
    sent = t.forward(TASK)
    assert sent.startswith("Kayıtlar ardışık bölümlere ayrılsın, ")
    assert sent.endswith(" tarafı etkilenmesin.")
    assert "zubrola" not in sent
    assert t.reverse(sent) == TASK


@pytest.mark.parametrize(
    "model",
    [
        Broken(),
        Model(unsure=("ardışık", "etkilenmesin", "ayrılsın", "bölümlere")),
        Model(names=None),
    ],
)
async def test_no_clear_answer_keeps_them_hidden(tmp_path: Path, model: Model) -> None:
    t = project(tmp_path)
    await release_words(model, t, tmp_path, TASK, Config())
    assert "ardışık" not in t.forward(TASK)


async def test_a_name_with_a_meaning_stays_hidden_also_later(tmp_path: Path) -> None:
    text = "havuzbaşı müşterisi ardışık günler istiyor"
    await release_words(Model(names=["havuzbaşı"]), project(tmp_path), tmp_path, text, Config())
    t, v = build_transformer(tmp_path, Config())  # the next session
    v.close()
    await release_words(Model(), t, tmp_path, text, Config())
    sent = t.forward(text)
    assert "havuzbaşı" not in sent
    assert "ardışık" in sent


async def test_names_and_words_the_scan_doubted_are_not_asked(tmp_path: Path) -> None:
    """The scan has read the project; one sentence is no reason to overrule it."""
    t = project(
        tmp_path,
        ("kestrelon", "Kestrelon", "sensitive", "product", "manifest", 9),
        ("zubrola", "zubrola", "unknown", "other", "scan", 4),
    )
    m = Model()
    text = "kestrelon ve zubrola için Gizem ardışık baksın"
    await release_words(m, t, tmp_path, text, Config())
    assert "ardışık" in m.asked
    assert not {"kestrelon", "zubrola", "Gizem"} & set(m.asked)
    sent = t.forward(text)
    assert "ardışık" in sent
    assert not any(x in sent for x in ("kestrelon", "zubrola", "Gizem"))


async def test_a_word_already_sent_under_an_alias_keeps_it(tmp_path: Path) -> None:
    t = project(tmp_path)
    before = t.forward(TASK)
    m = Model()
    await release_words(m, t, tmp_path, TASK, Config())
    assert m.asked == []
    assert t.forward(TASK) == before


async def test_secrets_are_not_shown_to_the_model(tmp_path: Path) -> None:
    t = project(tmp_path)
    key = "AKIA" + "Q7ZP3MKD2XWV9RTB"
    m = Model()
    text = f"anahtar {key} ardışık kullanılsın"
    await release_words(m, t, tmp_path, text, Config())
    assert "ardışık" in m.asked
    assert key not in m.seen
    assert key not in t.forward(text)


async def test_a_word_is_asked_once_per_project(tmp_path: Path) -> None:
    await release_words(Model(hide=("zubrola",)), project(tmp_path), tmp_path, TASK, Config())
    t, v = build_transformer(tmp_path, Config())
    v.close()
    m = Model()
    await release_words(m, t, tmp_path, TASK, Config())
    assert m.asked == []
    sent = t.forward(TASK)
    assert "ardışık" in sent
    assert "zubrola" not in sent


async def test_balanced_mode_has_nothing_to_ask(tmp_path: Path) -> None:
    m = Model()
    t = Transformer(b"k" * 32, strict=False)
    await release_words(m, t, tmp_path, TASK, Config())
    assert m.asked == []
