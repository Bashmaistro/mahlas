"""Names that are also ordinary words: no hand-written list, hidden when in doubt (§8)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mahlas.core.casing import fold
from mahlas.discovery.llm_pass import refine
from mahlas.discovery.names import lines_with, only_words
from mahlas.discovery.scanner import Scanner
from mahlas.discovery.vocabulary import get_vocabulary
from mahlas.llm.classifier import Classifier
from mahlas.vault.store import Vault

V = get_vocabulary()


class Model:
    name = model = "fake"

    def __init__(self, use: Any = "word", meaning: Any = "a thing") -> None:
        self.use, self.meaning = use, meaning

    async def complete_json(self, messages: Any, schema: Any, *, max_tokens: int) -> Any:
        fields = schema["properties"]
        if "results" in fields or "entities" in fields:
            return {"results": [], "entities": []}
        value = self.use if "enum" in next(iter(fields.values())) else self.meaning
        if isinstance(value, Exception):
            raise value
        return value(fields) if callable(value) else dict.fromkeys(fields, value)

    async def aclose(self) -> None: ...


def test_no_word_list_decides_that_a_name_is_a_word() -> None:
    for name in ("deniz", "duygu", "rose", "king", "barış", "ahmet"):
        assert V.is_name(fold(name)) and not V.is_safe(fold(name))
    assert V.is_safe("sen")  # far too frequent to be a name in running text
    assert V.is_safe("elif")  # a keyword


@pytest.mark.parametrize(
    "line",
    ["ask @deniz about it", "Deniz'e sor", "Deniz’in hesabı", "ayse deniz", "Deniz Kaya"],
)
def test_sure_signs_of_a_person_need_no_model(line: str) -> None:
    assert lines_with([("a", f"deniz seviyesi\n{line}\n")], {"deniz"}, V.is_name) == {}


def test_capitalized_lines_are_shown_first() -> None:
    text = "".join(f"deniz seviyesi {i}\n" for i in range(50)) + "Dün Deniz aradı\n"
    got = lines_with([("a", text)], {"deniz"}, V.is_name)["deniz"]
    assert got[0] == "Dün Deniz aradı" and len(got) == 12


@pytest.mark.parametrize(
    ("use", "meaning", "word"),
    [
        ("word", "sea", True),
        ("person", "sea", False),
        ("word", "-", False),
        ("word", "Deniz", False),  # the name itself is no meaning
        (RuntimeError("down"), "sea", False),
        ("word", RuntimeError("down"), False),
        (lambda f: {}, "sea", False),
        (lambda f: {**dict.fromkeys(f, "word"), next(iter(f)): "person"}, "sea", False),
    ],
)
async def test_hidden_unless_both_answers_are_clear(use: Any, meaning: Any, word: bool) -> None:
    texts = [("a", "deniz seviyesi\ndeniz rengi\n")]
    got = await only_words(Model(use, meaning), texts, {"deniz"}, V.is_name)
    assert got == ({"deniz"} if word else set())


async def test_the_scan_uses_it(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("deniz = 1  # deniz seviyesi\nrose = 2\n# ask @rose\n", "utf-8")
    for model, hidden in ((Model(), {"rose"}), (Model("person"), {"deniz", "rose"})):
        vault = Vault(tmp_path / f"{len(hidden)}.db")
        scanner = Scanner(tmp_path, vault, V)
        report = scanner.run()
        before = {d.norm for d in report.decisions if d.decision == "sensitive"}
        assert {"deniz", "rose"} <= before  # without a model they all stay hidden
        await refine(scanner, report, Classifier(model), threshold=0.7, doc_paths=[])
        after = {d.norm for d in report.decisions if d.decision == "sensitive"}
        assert after & {"deniz", "rose"} == hidden
        vault.close()
