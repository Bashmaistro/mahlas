"""An alias must not be part of an ordinary word: reverse would change that word (I2)."""

from __future__ import annotations

from pathlib import Path

from mahlas.core.transform import Transformer
from mahlas.discovery.vocabulary import part_of_word
from mahlas.vault.store import Vault

KEY = b"k" * 32


def test_words_of_other_languages_are_known() -> None:
    check = part_of_word(["zubrolata"])
    assert check("vertu") and check("ubrol")  # ouverture, and a word of the project
    assert not check("velmorazu")


def test_generation_avoids_parts_of_words() -> None:
    plain = Transformer(KEY)
    plain.add_term("Globex", "org")
    first = next(iter(plain.by_alias))
    t = Transformer(KEY, in_real_word=lambda w: w == first)
    t.add_term("Globex", "org")
    assert first not in t.by_alias


def test_a_stored_bad_alias_is_replaced_for_good(tmp_path: Path) -> None:
    vault = Vault(tmp_path / "vault.db")
    old = Transformer(KEY)
    old.load_variant("globex", "vertu", "Globex")
    old.journal.append(("variant", "globex", "vertu", "Globex"))
    old.add_term("Globex", "org")
    old.forward("Globex GLOBEX")
    vault.flush(old)
    text = "Globex: l'ouverture"
    for _ in range(2):  # the second start finds a clean vault
        t = Transformer(KEY, in_real_word=part_of_word())
        vault.load_into(t)
        if t.retire_bad_aliases():
            vault.drop_aliases_except(set(t.by_alias))
        t.add_term("Globex", "org")
        sent = t.forward(text)
        assert "ouverture" in sent and "Globex" not in sent
        assert t.reverse(sent) == text
        vault.flush(t)
    assert t.retire_bad_aliases() == 0
    vault.close()
