from __future__ import annotations

import pytest

from mahlas.discovery.vocabulary import Vocabulary, ascii_fold, get_vocabulary


@pytest.fixture(scope="module")
def v() -> Vocabulary:
    return get_vocabulary()


@pytest.mark.parametrize(
    "word",
    ["loan", "loans", "interest", "calculator", "btn", "ctx", "dto", "kubernetes",
     "anthropic", "claude", "entrypoint", "grep", "markdown", "codebase", "subagents", "matplotlib", "ollama",
     "worktree", "refactor", "heredoc", "ripgrep", "kredi", "kredilerin", "müşteri", "musteri", "müşterilerden", "servisi", "faizi", "hesap"],
)  # fmt: skip
def test_safe_words(v: Vocabulary, word: str) -> None:
    assert v.is_safe(word)


@pytest.mark.parametrize(
    "word",
    [
        "globex",
        "initech",
        "ahmet",
        "mehmet",
        "yılmaz",
        "yilmaz",
        "işıl",
        "john",
        "akbank",
        "zukeno",
    ],
)
def test_not_safe(v: Vocabulary, word: str) -> None:
    assert not v.is_safe(word)


def test_names_beat_frequency_also_when_they_are_words(v: Vocabulary) -> None:
    assert v.is_word("ahmet") and v.is_name("ahmet") and not v.is_safe("ahmet")
    # Only a scan with the local model can release one (test_name_words.py).
    assert v.is_word("deniz") and not v.is_safe("deniz")
    assert v.is_safe("mark")


def test_ascii_fold() -> None:
    assert ascii_fold("Müşteri") == "musteri"
    assert ascii_fold("IŞIK") == ascii_fold("ışık") == "isik"


def test_placeholder_parts_are_safe(v: Vocabulary) -> None:
    assert v.is_safe("mahlas") and v.is_safe("secret")
