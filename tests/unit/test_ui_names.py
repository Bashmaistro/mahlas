"""Confirming guessed names from the window."""

from __future__ import annotations

from pathlib import Path

from mahlas.config import Config
from mahlas.engine import build_transformer, state_dir
from mahlas.ui.names import decide, guessed
from mahlas.vault.store import Vault


def test_choices_are_kept_and_used(tmp_path: Path) -> None:
    vault = Vault(state_dir(tmp_path) / "vault.db")
    vault.set_terms(
        [
            ("globextogether", "GlobexTogether", "sensitive", "other", "compound", 3),
            ("visionthing", "VisionThing", "sensitive", "other", "compound", 9),
            ("kestrelon", "Kestrelon", "sensitive", "product", "manifest", 50),
        ]
    )
    vault.close()
    assert guessed(tmp_path) == [("VisionThing", 9), ("GlobexTogether", 3)]
    decide(tmp_path, ["GlobexTogether", "Zubrola"], ["VisionThing"])
    assert guessed(tmp_path) == []
    t, v = build_transformer(tmp_path, Config())
    sent = t.forward("GlobexTogether VisionThing Zubrola Kestrelon")
    v.close()
    assert "VisionThing" in sent
    assert not any(x in sent for x in ("GlobexTogether", "Zubrola", "Kestrelon"))
