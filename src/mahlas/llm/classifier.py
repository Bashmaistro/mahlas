"""T1 term classification and T2 free-text NER (ARCHITECTURE §9.2, §9.3).

temperature 0, fixed few-shot prompts, JSON schema validation, JSON repair and
up to two retries. A batch that still fails leaves its terms UNKNOWN, which in
strict mode means pseudonymized: fail-closed.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from importlib import resources
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from mahlas.core.casing import fold
from mahlas.llm.backend import LLMBackend, LLMError

log = logging.getLogger("mahlas.llm")

Category = Literal[
    "org", "person", "product", "codename", "domain", "location", "generic", "public_lib", "other"
]
CONTEXT_CHARS = 200
TOKENS_PER_TERM = 60


class Verdict(BaseModel):
    term: str
    category: Category = "other"
    sensitive: bool
    confidence: float = Field(ge=0.0, le=1.0)


class T1Result(BaseModel):
    results: list[Verdict]


MAX_ENTITIES = 60


class Entity(BaseModel):
    text: str
    category: Category = "other"
    confidence: float = Field(ge=0.0, le=1.0)


class T2Result(BaseModel):
    # A limit in the schema: without one a small model repeats names until the token limit and
    # the whole batch is lost.
    entities: list[Entity] = Field(max_length=MAX_ENTITIES)


@dataclass
class TermInput:
    term: str
    contexts: list[str] = field(default_factory=list)


def _prompt(name: str) -> str:
    return resources.files("mahlas.llm.prompts").joinpath(name).read_text(encoding="utf-8")


@dataclass
class Stats:
    batches: int = 0
    failed_batches: int = 0
    retries: int = 0


class Classifier:
    def __init__(
        self,
        backend: LLMBackend,
        *,
        batch_size: int = 50,
        concurrency: int = 2,
        max_contexts: int = 3,
        retries: int = 2,
    ) -> None:
        self.backend = backend
        self.batch_size = max(1, batch_size)
        self.max_contexts = max_contexts
        self.retries = retries
        self._sem = asyncio.Semaphore(max(1, concurrency))
        self.stats = Stats()

    # ------------------------------------------------------------ T1

    async def classify_terms(self, items: list[TermInput]) -> dict[str, Verdict]:
        """``fold(term) -> Verdict`` for every term the model answered validly."""
        batches = [items[i : i + self.batch_size] for i in range(0, len(items), self.batch_size)]
        results = await asyncio.gather(*(self._t1_batch(b) for b in batches))
        out: dict[str, Verdict] = {}
        for r in results:
            out.update(r)
        return out

    async def _t1_batch(self, batch: list[TermInput]) -> dict[str, Verdict]:
        payload = [
            {
                "term": it.term,
                "contexts": [c[:CONTEXT_CHARS] for c in it.contexts[: self.max_contexts]],
            }
            for it in batch
        ]
        messages = [
            {"role": "system", "content": _prompt("classify_terms.md")},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ]
        wanted = {fold(it.term) for it in batch}
        parsed = await self._ask(messages, T1Result, TOKENS_PER_TERM * len(batch) + 200)
        if parsed is None:
            return {}
        assert isinstance(parsed, T1Result)
        return {fold(v.term): v for v in parsed.results if fold(v.term) in wanted}

    # ------------------------------------------------------------ T2

    async def extract_entities(self, texts: list[str], chunk: int = 20) -> list[Entity]:
        groups = [texts[i : i + chunk] for i in range(0, len(texts), chunk)]
        results = await asyncio.gather(*(self._t2_group(g) for g in groups))
        return [e for r in results for e in r]

    async def _t2_group(self, texts: list[str]) -> list[Entity]:
        messages = [
            {"role": "system", "content": _prompt("ner_freetext.md")},
            {"role": "user", "content": json.dumps([t[:1000] for t in texts], ensure_ascii=False)},
        ]
        parsed = await self._ask(messages, T2Result, 250 * len(texts) + 400)
        if parsed is None:
            return []
        assert isinstance(parsed, T2Result)
        return parsed.entities

    # ------------------------------------------------------------ shared

    async def _ask(
        self, messages: list[dict[str, str]], model: type[BaseModel], max_tokens: int
    ) -> BaseModel | None:
        schema = model.model_json_schema()
        async with self._sem:
            self.stats.batches += 1
            for attempt in range(self.retries + 1):
                try:
                    raw = await self.backend.complete_json(messages, schema, max_tokens=max_tokens)
                    if raw is None:  # null backend
                        return None
                    if isinstance(raw, list) and model is T1Result:
                        raw = {"results": raw}  # common small-model shortcut
                    return model.model_validate(raw)
                except (LLMError, ValidationError) as e:
                    log.warning("LLM batch attempt %d failed: %s", attempt + 1, type(e).__name__)
                    if attempt < self.retries:
                        self.stats.retries += 1
            self.stats.failed_batches += 1
            return None
