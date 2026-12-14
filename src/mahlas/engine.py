"""Wire config, vault, policy file and transformer into a proxy pipeline."""

from __future__ import annotations

from pathlib import Path

from mahlas.audit.log import AuditLog
from mahlas.config import Config
from mahlas.core.transform import Transformer
from mahlas.proxy.anthropic.pipeline import AnthropicPipeline
from mahlas.vault.store import Vault
from mahlas.vault.termsfile import TermsFile

STATE_DIR = ".mahlas"
# vault.db, audit and recordings stay local; terms.yaml is meant to be committed.
STATE_GITIGNORE = "*\n!.gitignore\n!terms.yaml\n"


def state_dir(root: Path) -> Path:
    d = root / STATE_DIR
    d.mkdir(parents=True, exist_ok=True)
    gi = d / ".gitignore"
    if not gi.exists():
        gi.write_text(STATE_GITIGNORE, encoding="utf-8")
    return d


def build_transformer(root: Path, cfg: Config) -> tuple[Transformer, Vault]:
    d = state_dir(root)
    vault = Vault(d / "vault.db")
    vault.start_session()
    t = Transformer(
        vault.project_key,
        substring_min_len=cfg.policy.substring_min_len,
        min_term_len=cfg.policy.min_term_len,
    )
    vault.load_into(t)
    TermsFile.load(d / "terms.yaml").apply(t)
    vault.flush(t)
    return t, vault


def build_pipeline(root: Path, cfg: Config) -> AnthropicPipeline:
    t, vault = build_transformer(root, cfg)
    audit = AuditLog(
        root / STATE_DIR / "audit", enabled=cfg.audit.enabled, payloads=cfg.audit.payloads
    )
    return AnthropicPipeline(
        t,
        vault=vault,
        audit=audit,
        media_policy=cfg.proxy.media_policy,
        add_note=cfg.proxy.inject_note,
    )
