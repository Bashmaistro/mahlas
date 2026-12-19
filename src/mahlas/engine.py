"""Wire config, vault, policy file and transformer into a proxy pipeline."""

from __future__ import annotations

import logging
import os
from pathlib import Path

from mahlas.audit.log import AuditLog
from mahlas.config import Config
from mahlas.core.transform import Transformer
from mahlas.discovery.vocabulary import get_vocabulary, part_of_word
from mahlas.llm.backend import LLMError, make_backend
from mahlas.llm.classifier import Classifier
from mahlas.llm.worker import Worker
from mahlas.proxy.anthropic.pipeline import AnthropicPipeline
from mahlas.vault.store import Vault
from mahlas.vault.termsfile import TermsFile

log = logging.getLogger("mahlas.engine")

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
    strict = cfg.policy.mode == "strict"
    vocab = get_vocabulary(cfg.vocab.en_zipf, cfg.vocab.tr_zipf)
    t = Transformer(
        vault.project_key,
        substring_min_len=cfg.policy.substring_min_len,
        min_term_len=cfg.policy.min_term_len,
        strict=strict,
        is_safe_word=vocab.is_ordinary,
        in_real_word=part_of_word([n for n, *_ in vault.terms()]),
    )
    vault.load_into(t)
    if t.retire_bad_aliases():
        vault.drop_aliases_except(set(t.by_alias))
    # Scan decisions first; terms.yaml (the user) is applied last and wins.
    decided: set[str] = set()
    for norm, surface, decision, category, _source, _count in vault.terms():
        if decision == "sensitive" and len(norm) >= t.min_term_len:
            t.add_term(surface, category, source="scan")
            decided.add(norm)
        elif decision == "safe":
            t.add_safe(surface)
            decided.add(norm)
    # Verdicts from the background classifier of earlier sessions (D8: SAFE ones
    # apply from a new session on). Scan decisions and terms.yaml outrank them.
    if cfg.llm.backend != "null" and cfg.llm.model:
        key = f"{cfg.llm.backend}:{cfg.llm.model}"
        for norm, (sensitive, category, conf) in vault.llm_verdicts(key).items():
            if norm in decided or conf < cfg.llm.confidence_threshold:
                continue
            if sensitive and len(norm) >= t.min_term_len:
                t.add_term(norm, category, "boundary", source="llm")
            elif not sensitive:
                t.add_safe(norm)
    TermsFile.load(d / "terms.yaml").apply(t)
    vault.flush(t)
    return t, vault


def build_worker(t: Transformer, vault: Vault, cfg: Config) -> Worker | None:
    """The background classifier, if a local model is configured (and strict mode is on)."""
    if cfg.llm.backend == "null" or not t.strict:
        return None
    key = os.environ.get(cfg.llm.api_key_env) if cfg.llm.api_key_env else None
    try:
        backend = make_backend(
            cfg.llm.backend,
            cfg.llm.base_url,
            cfg.llm.model,
            allow_remote=cfg.llm.allow_remote,
            api_key=key,
            timeout=cfg.llm.timeout_s,
        )
    except LLMError as e:
        log.warning("background classifier disabled: %s", e)
        return None
    clf = Classifier(
        backend,
        batch_size=cfg.llm.batch_size,
        concurrency=cfg.llm.concurrency,
        max_contexts=cfg.llm.max_contexts,
    )
    return Worker(t, clf, vault, threshold=cfg.llm.confidence_threshold)


def build_pipeline(root: Path, cfg: Config) -> AnthropicPipeline:
    t, vault = build_transformer(root, cfg)
    audit = AuditLog(
        root / STATE_DIR / "audit",
        enabled=cfg.audit.enabled,
        payloads=cfg.audit.payloads,
        keep_last=cfg.audit.keep_last,
    )
    pipe = AnthropicPipeline(
        t,
        vault=vault,
        audit=audit,
        media_policy=cfg.proxy.media_policy,
        add_note=cfg.proxy.inject_note,
    )
    pipe.worker = build_worker(t, vault, cfg)
    return pipe
