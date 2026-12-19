"""Configuration loaded from ``mahlas.toml`` (ARCHITECTURE §18)."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProxyConfig(_Section):
    host: str = "127.0.0.1"
    port: int = 0
    upstream: str = "https://api.anthropic.com"
    openai_upstream: str = "https://api.openai.com"  # for OpenAI-compatible clients
    unknown_endpoint_policy: Literal["block", "passthrough-if-no-body"] = "block"
    media_policy: Literal["block", "warn", "allow"] = "warn"
    inject_note: bool = True


class PolicyConfig(_Section):
    mode: Literal["strict", "balanced"] = "strict"
    min_term_len: int = 3
    substring_min_len: int = 5
    anonymize_uuids: bool = False


class ScanConfig(_Section):
    exclude: list[str] = [
        "node_modules", "bin", "obj", "dist", "build", "target", ".venv", "venv", "vendor",
        "__pycache__", ".idea", ".vscode",
    ]  # fmt: skip
    languages: str = "auto"


class VocabConfig(_Section):
    en_zipf: float = 2.5
    tr_zipf: float = 3.5


class LLMConfig(_Section):
    backend: Literal["openai_compat", "ollama", "null"] = "null"
    base_url: str = "http://127.0.0.1:11434/v1"
    model: str = ""
    api_key_env: str = ""  # name of an env var holding a key, for servers that want one
    batch_size: int = 50
    max_contexts: int = 3
    concurrency: int = 2
    confidence_threshold: float = 0.7
    review_below_zipf: float = 4.0  # weakly-SAFE words the model may upgrade; 0 disables
    allow_remote: bool = False
    timeout_s: float = 300.0


class AuditConfig(_Section):
    enabled: bool = True
    payloads: bool = False
    keep_last: int = 20  # egress payloads kept for `mahlas inspect`; 0 disables


class ShadowConfig(_Section):
    never: list[str] = []  # glob patterns of files Claude never gets, not even pseudonymized
    partial: bool = True  # only the parts of long files the task needs
    hide_comments: bool = True
    narrow_task: bool = True  # leave out sentences that are only background


class Config(_Section):
    proxy: ProxyConfig = ProxyConfig()
    policy: PolicyConfig = PolicyConfig()
    audit: AuditConfig = AuditConfig()
    scan: ScanConfig = ScanConfig()
    vocab: VocabConfig = VocabConfig()
    llm: LLMConfig = LLMConfig()
    shadow: ShadowConfig = ShadowConfig()

    @classmethod
    def load(cls, path: Path | None) -> Config:
        if path is None or not path.exists():
            return cls()
        with path.open("rb") as f:
            data = tomllib.load(f)
        # Sections owned by later milestones are accepted and ignored for now.
        known = {k: v for k, v in data.items() if k in cls.model_fields}
        return cls.model_validate(known)
