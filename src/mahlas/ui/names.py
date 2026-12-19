"""The names the scan hides on a guess, for the user to confirm (ARCHITECTURE §8)."""

from __future__ import annotations

from pathlib import Path

from mahlas.core.casing import fold
from mahlas.engine import state_dir
from mahlas.vault.store import Vault
from mahlas.vault.termsfile import TermsFile

GUESSED = ("compound", "llm", "llm-ner", "gazetteer")


def guessed(root: Path) -> list[tuple[str, int]]:
    """Hidden on a guess, most used first, compounds (likely products) before the rest."""
    vault = Vault(state_dir(root) / "vault.db")
    try:
        rows = [r for r in vault.terms() if r[2] == "sensitive" and r[4] in GUESSED]
    finally:
        vault.close()
    rows.sort(key=lambda r: (r[4] != "compound", -r[5]))
    return [(r[1], r[5]) for r in rows]


def decide(root: Path, hide: list[str], show: list[str]) -> None:
    """Save the user's choices in terms.yaml. They win over every later scan."""
    d = state_dir(root)
    tf = TermsFile.load(d / "terms.yaml")
    vault = Vault(d / "vault.db")
    try:
        for name in hide:
            tf.decide(name, "sensitive", "other")
            vault.set_decision(fold(name), "sensitive", "other", "user")
        for name in show:
            tf.decide(name, "safe", "generic")
            vault.set_decision(fold(name), "safe", "generic", "user")
    finally:
        vault.close()
    tf.save(d / "terms.yaml")
