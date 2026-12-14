"""Background classification of UNKNOWN terms seen at runtime (ARCHITECTURE §9.4).

Never on the request path: it runs as an asyncio task beside the proxy and only
talks to the local model. Decisions follow D8: a SENSITIVE verdict applies at
once (the term is already pseudonymized; it just joins the leak guard), a SAFE
verdict is cached and takes effect in the next session.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from mahlas.core.transform import UNKNOWN_SOURCE, Transformer
from mahlas.llm.classifier import Classifier, TermInput
from mahlas.vault.store import Vault

log = logging.getLogger("mahlas.worker")


@dataclass
class WorkerStats:
    classified: int = 0
    promoted: int = 0
    cached_safe: int = 0


class Worker:
    def __init__(self, t: Transformer, classifier: Classifier, vault: Vault, *,
                 threshold: float, interval_s: float = 5.0) -> None:  # fmt: skip
        self.t = t
        self.classifier = classifier
        self.vault = vault
        self.threshold = threshold
        self.interval_s = interval_s
        self.model_key = f"{classifier.backend.name}:{classifier.backend.model}"
        self.stats = WorkerStats()
        t.collect_unknown = True

    async def run(self) -> None:
        while True:
            await asyncio.sleep(self.interval_s)
            try:
                await self.step()
            except asyncio.CancelledError:
                raise
            except Exception:  # the worker must never take the proxy down
                log.exception("background classification failed")

    async def step(self) -> int:
        pending, self.t.pending_unknown = self.t.pending_unknown, {}
        if not pending:
            return 0
        cached = self.vault.llm_verdicts(self.model_key)
        todo = [TermInput(surface, ctx) for n, (surface, ctx) in pending.items() if n not in cached]
        verdicts = await self.classifier.classify_terms(todo)
        self.vault.put_llm_verdicts(
            self.model_key,
            [(n, v.sensitive, v.category, v.confidence) for n, v in verdicts.items()],
        )
        self.stats.classified += len(verdicts)
        for norm, v in verdicts.items():
            if v.confidence < self.threshold:
                continue
            if v.sensitive:
                info = self.t.terms.get(norm)
                if info is not None and info.source == UNKNOWN_SOURCE:
                    # Same alias (the variant exists), boundary mode as before: no churn.
                    self.t.add_term(pending[norm][0], v.category, "boundary", source="llm")
                    self.stats.promoted += 1
            else:
                self.stats.cached_safe += 1
        self.vault.flush(self.t)
        return len(verdicts)
