from __future__ import annotations

from pathlib import Path

from mahlas.core.transform import Transformer
from mahlas.vault.store import Vault
from mahlas.vault.termsfile import TermsFile

TERMS = """
sensitive:
  - term: Globex
    category: org
  - term: Kasırga
    category: codename
    match: substring
  - term: globex-bank.com.tr
    category: domain
safe:
  - Contoso
patterns:
  - name: internal-ticket
    regex: 'PRJ-\\d{4,}'
"""


def _load(root: Path) -> tuple[Vault, Transformer]:
    vault = Vault(root / "vault.db")
    t = Transformer(vault.project_key)
    vault.load_into(t)
    tf = root / "terms.yaml"
    tf.write_text(TERMS, encoding="utf-8")
    TermsFile.load(tf).apply(t)
    return vault, t


def test_terms_file_domain_split_and_patterns(tmp_path: Path) -> None:
    _, t = _load(tmp_path)
    assert {"globex", "kasirga", "globex-bank"} <= set(t.terms)
    assert "contoso" in t.safe
    assert "PRJ-12345" not in t.forward("see PRJ-12345")
    out = t.forward("api.globex-bank.com.tr")
    assert out.endswith(".com.tr") and "globex" not in out


def test_vault_persists_mappings_and_never_secrets(tmp_path: Path) -> None:
    vault, t = _load(tmp_path)
    text = 'Globex KASIRGA ahmet@globex.com 10.20.30.40 password = "hunter2xyz"'
    out1 = t.forward(text)
    vault.flush(t)
    vault.close()

    raw = b"".join(p.read_bytes() for p in tmp_path.glob("vault.db*"))
    assert b"hunter2xyz" not in raw  # I8

    vault2, t2 = _load(tmp_path)
    out2 = t2.forward(text)
    # Same aliases and fakes across sessions; the secret placeholder is derived
    # from the project key, so it is stable without being persisted.
    assert out2 == out1
    assert t2.reverse(out2) == text
    vault2.close()
