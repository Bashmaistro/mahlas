"""Words of the user's message that the project does not know (ARCHITECTURE §10.5)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from mahlas.config import Config
from mahlas.core.transform import Transformer
from mahlas.engine import build_transformer, state_dir
from mahlas.shadow.words import settle_words
from mahlas.ui.names import decide, guessed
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
        kind: str | None = "name",
    ) -> None:
        self.kind = kind
        self.use = "word"
        self.hide, self.unsure, self.names = hide, unsure, names
        self.asked: list[str] = []
        self.seen = ""

    async def complete_json(self, messages: Any, schema: Any, *, max_tokens: int) -> Any:
        self.seen += messages[-1]["content"]
        if "names" in schema["properties"]:
            return {"names": self.names}
        if "field" in schema["properties"]:
            word = messages[-1]["content"]
            return {"field": "work" if word in ("müşterisi", "projesi") else "other"}
        if "kind" in schema["properties"]:
            if self.kind is None:
                raise RuntimeError("down")
            return {"refers_to": "x", "kind": self.kind}
        if "l0" in schema["properties"]:
            return {k: self.use for k in schema["properties"]}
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
    await settle_words(Model(hide=("zubrola",)), t, tmp_path, TASK, Config())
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
    await settle_words(model, t, tmp_path, TASK, Config())
    assert "ardışık" not in t.forward(TASK)


async def test_a_name_with_a_meaning_stays_hidden_also_later(tmp_path: Path) -> None:
    text = "havuzbaşı müşterisi ardışık günler istiyor"
    await settle_words(Model(names=["havuzbaşı"]), project(tmp_path), tmp_path, text, Config())
    t, v = build_transformer(tmp_path, Config())  # the next session
    v.close()
    await settle_words(Model(), t, tmp_path, text, Config())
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
    await settle_words(m, t, tmp_path, text, Config())
    assert "ardışık" in m.asked
    assert not {"kestrelon", "zubrola", "Gizem"} & set(m.asked)
    sent = t.forward(text)
    assert "ardışık" in sent
    assert not any(x in sent for x in ("kestrelon", "zubrola", "Gizem"))


async def test_a_word_already_sent_under_an_alias_keeps_it(tmp_path: Path) -> None:
    t = project(tmp_path)
    before = t.forward(TASK)
    m = Model()
    await settle_words(m, t, tmp_path, TASK, Config())
    assert m.asked == []
    assert t.forward(TASK) == before


async def test_secrets_are_not_shown_to_the_model(tmp_path: Path) -> None:
    t = project(tmp_path)
    key = "AKIA" + "Q7ZP3MKD2XWV9RTB"
    m = Model()
    text = f"anahtar {key} ardışık kullanılsın"
    await settle_words(m, t, tmp_path, text, Config())
    assert "ardışık" in m.asked
    assert key not in m.seen
    assert key not in t.forward(text)


async def test_a_word_is_asked_once_per_project(tmp_path: Path) -> None:
    await settle_words(Model(hide=("zubrola",)), project(tmp_path), tmp_path, TASK, Config())
    t, v = build_transformer(tmp_path, Config())
    v.close()
    m = Model()
    await settle_words(m, t, tmp_path, TASK, Config())
    assert m.asked == []
    sent = t.forward(TASK)
    assert "ardışık" in sent
    assert "zubrola" not in sent


async def test_balanced_mode_has_nothing_to_ask(tmp_path: Path) -> None:
    m = Model()
    t = Transformer(b"k" * 32, strict=False)
    await settle_words(m, t, tmp_path, TASK, Config())
    assert m.asked == []


TURNA = "turna projesi yavaş, kuyruğu düzelt"


@pytest.mark.parametrize("kind", ["name", None])
async def test_a_dictionary_word_used_as_a_name_is_hidden(tmp_path: Path, kind: str | None) -> None:
    """Also when the last question fails. The generic word next to it stays readable."""
    t = project(tmp_path)
    assert "turna" in t.forward(TURNA)  # the dictionary alone lets it through
    m = Model(names=["turna projesi"], kind=kind)
    assert await settle_words(m, t, tmp_path, TURNA, Config()) == ["turna"]
    sent = t.forward(TURNA)
    assert "turna" not in sent
    assert "projesi yavaş" in sent
    assert t.reverse(sent) == TURNA
    later, v = build_transformer(tmp_path, Config())
    v.close()
    assert "turna" not in later.forward(TURNA)


async def test_its_everyday_meaning_stays_readable(tmp_path: Path) -> None:
    t = project(tmp_path)
    m = Model(names=["turna"], kind="word")
    assert await settle_words(m, t, tmp_path, "turna simgesini büyüt", Config()) == []
    assert "turna" in t.forward("turna simgesini büyüt")


async def test_the_user_and_the_scan_win_over_one_message(tmp_path: Path) -> None:
    t = project(tmp_path, ("turna", "turna", "safe", "generic", "vocab-weak", 5))
    assert await settle_words(Model(names=["turna"]), t, tmp_path, TURNA, Config()) == []
    assert "turna" in t.forward(TURNA)


async def test_a_wrong_guess_can_be_undone(tmp_path: Path) -> None:
    t = project(tmp_path)
    await settle_words(Model(names=["turna"]), t, tmp_path, TURNA, Config())
    assert guessed(tmp_path) == [("turna", 1)]
    decide(tmp_path, [], ["turna"])
    t, v = build_transformer(tmp_path, Config())
    v.close()
    assert await settle_words(Model(names=["turna"]), t, tmp_path, TURNA, Config()) == []
    assert "turna" in t.forward(TURNA)


RIVER = "Haritada nehir katmanını aç"


async def test_a_name_in_its_everyday_meaning_is_readable(tmp_path: Path) -> None:
    t = project(tmp_path)
    assert "nehir" not in project(tmp_path).forward(RIVER)
    await settle_words(Model(kind="word"), t, tmp_path, RIVER, Config())
    assert "nehir" in t.forward(RIVER)
    later, v = build_transformer(tmp_path, Config())  # decided for this message only
    v.close()
    assert "nehir" not in later.forward(RIVER)


@pytest.mark.parametrize("how", ["person", "named", "no answer", "apostrophe", "scan"])
async def test_a_person_stays_hidden(tmp_path: Path, how: str) -> None:
    rows = [("nehir", "Nehir", "sensitive", "person", "gazetteer", 2)] if how == "scan" else []
    t = project(tmp_path, *rows)  # type: ignore[arg-type]
    m = Model(kind={"named": "name", "no answer": None}.get(how, "word"))
    m.use = "person" if how == "person" else "word"
    text = "Bunu Nehir'e sor" if how == "apostrophe" else "bunu nehir istedi"
    await settle_words(m, t, tmp_path, text, Config())
    assert "nehir" not in t.forward(text).lower()


async def test_a_word_in_one_message_can_be_a_person_in_the_next(tmp_path: Path) -> None:
    t = project(tmp_path)
    await settle_words(Model(kind="word"), t, tmp_path, RIVER, Config())
    t.forward(RIVER)
    m = Model()
    m.use = "person"
    await settle_words(m, t, tmp_path, "bunu nehir istedi", Config())
    sent = t.forward("bunu nehir istedi")
    assert "nehir" not in sent
    assert t.reverse(sent) == "bunu nehir istedi"
