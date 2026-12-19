from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from mahlas.config import Config, LLMConfig, ProxyConfig
from mahlas.core.transform import Transformer
from mahlas.discovery.llm_pass import refine
from mahlas.discovery.scanner import Scanner
from mahlas.discovery.vocabulary import get_vocabulary
from mahlas.engine import build_transformer
from mahlas.llm.classifier import Classifier
from mahlas.llm.worker import Worker
from mahlas.proxy.app import create_app
from mahlas.vault.store import Vault

VERDICTS = {
    "zorbatron": ("codename", True, 0.9),
    "quuxlib": ("public_lib", False, 0.95),
    "maybeword": ("other", True, 0.4),  # below threshold: stays UNKNOWN
}


class Judge:
    """A fake local model: answers T1 from VERDICTS and T2 with one name."""

    name = "ollama"
    model = "judge"

    def __init__(self) -> None:
        self.calls = 0

    async def complete_json(
        self, messages: list[dict[str, str]], schema: dict[str, Any], *, max_tokens: int
    ) -> Any:
        self.calls += 1
        payload = json.loads(messages[1]["content"])
        if "entities" in schema.get("properties", {}):
            return {"entities": [{"text": "Berkcan", "category": "person", "confidence": 0.9}]}
        out = []
        for item in payload:
            cat, sens, conf = VERDICTS.get(item["term"].lower(), ("other", True, 0.2))
            out.append(
                {"term": item["term"], "category": cat, "sensitive": sens, "confidence": conf}
            )
        return {"results": out}

    async def aclose(self) -> None:
        return None


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "app.py").write_text("import quuxlib\n# Zorbatron rollout\nMaybeword = 1\n")
    (tmp_path / "NOTES.md").write_text("Ask Berkcan before changing the rollout of this service.\n")
    return tmp_path


async def test_refine_scan_with_local_model(repo: Path) -> None:
    vault = Vault(repo / ".mahlas" / "vault.db")
    scanner = Scanner(repo, vault, get_vocabulary())
    report = scanner.run()
    judge = Judge()
    lr = await refine(scanner, report, Classifier(judge), threshold=0.7, doc_paths=report.paths)
    d = {x.norm: (x.decision, x.source) for x in report.decisions}
    assert d["zorbatron"] == ("sensitive", "llm")
    assert d["quuxlib"] == ("safe", "llm")
    assert d["maybeword"] == ("unknown", "scan")
    assert d["berkcan"] == ("sensitive", "llm-ner")
    assert lr.to_sensitive == 1 and lr.to_safe == 1 and lr.ner_terms == 1

    # Classified once per project and model: a second run only asks for new terms.
    calls = judge.calls
    report = scanner.run()
    lr = await refine(scanner, report, Classifier(judge), threshold=0.7, doc_paths=[])
    assert lr.classified == 0 and lr.cached >= 2 and judge.calls == calls
    vault.close()


def strict_t() -> Transformer:
    return Transformer(b"k" * 32, strict=True, is_safe_word=get_vocabulary().is_safe)


async def test_worker_promotes_sensitive_and_caches_safe(tmp_path: Path) -> None:
    t = strict_t()
    vault = Vault(tmp_path / "vault.db")
    w = Worker(t, Classifier(Judge()), vault, threshold=0.7, interval_s=0.01)
    y = t.forward('token = "abcd1234" # Zorbatron and Quuxlib and Maybeword')
    assert set(t.pending_unknown) == {"zorbatron", "quuxlib", "maybeword"}
    contexts = [c for _, ctxs in t.pending_unknown.values() for c in ctxs]
    assert contexts and all("abcd1234" not in c and "****" in c for c in contexts)
    assert t.leaks("Zorbatron") == []  # UNKNOWN terms are not leak-guard terms yet
    assert await w.step() == 3
    assert t.terms["zorbatron"].source == "llm"
    assert t.leaks("Zorbatron") != []  # now it is
    assert (
        t.forward('token = "abcd1234" # Zorbatron and Quuxlib and Maybeword') == y
    )  # same aliases
    assert t.terms["quuxlib"].source == "unknown"  # SAFE waits for the next session (D8)
    assert w.stats.promoted == 1 and w.stats.cached_safe == 1
    assert vault.llm_verdicts("ollama:judge")["quuxlib"][0] is False
    assert await w.step() == 0
    vault.close()


def test_next_session_applies_cached_verdicts(tmp_path: Path) -> None:
    cfg = Config(llm=LLMConfig(backend="ollama", model="judge"))
    t, vault = build_transformer(tmp_path, cfg)
    vault.put_llm_verdicts(
        "ollama:judge",
        [("quuxlib", False, "public_lib", 0.95), ("zorbatron", True, "codename", 0.9)],
    )
    vault.close()
    t, vault = build_transformer(tmp_path, cfg)
    assert t.forward("Quuxlib") == "Quuxlib"
    assert "zorbatron" in t.terms and t.forward("Zorbatron") != "Zorbatron"
    vault.close()


async def test_background_task_runs_with_the_app() -> None:
    ran = asyncio.Event()
    stopped = asyncio.Event()

    async def job() -> None:
        ran.set()
        try:
            await asyncio.sleep(3600)
        finally:
            stopped.set()

    app = create_app(ProxyConfig(), client=httpx.AsyncClient(), background=[job])
    async with app.router.lifespan_context(app):
        await asyncio.wait_for(ran.wait(), 1)
    assert stopped.is_set()


class Names(Judge):
    """Finds names where there are none, as a small model does in lists of numbers."""

    async def complete_json(self, messages: Any, schema: Any, *, max_tokens: int) -> Any:
        if "entities" in schema["properties"]:
            found = ["100", "Tagebuch", "6839012345", "Berkcan"]
            return {
                "entities": [{"text": x, "category": "other", "confidence": 0.9} for x in found]
            }
        return await super().complete_json(messages, schema, max_tokens=max_tokens)


async def test_numbers_and_foreign_words_are_not_names(repo: Path) -> None:
    vault = Vault(repo / ".mahlas" / "vault.db")
    scanner = Scanner(repo, vault, get_vocabulary())
    report = scanner.run()
    await refine(scanner, report, Classifier(Names()), threshold=0.7, doc_paths=report.paths)
    hidden = {x.norm for x in report.decisions if x.source == "llm-ner"}
    assert hidden == {"6839012345", "berkcan"}
    vault.close()
