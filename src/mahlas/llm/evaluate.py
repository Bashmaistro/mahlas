"""``mahlas eval``: measure term classification on a labeled set (ARCHITECTURE §9.5).

Mirrors the real pipeline: the names list and the vocabulary decide first, and
only what they leave UNKNOWN reaches the model. In strict mode UNKNOWN means
pseudonymized, so the *effective* recall counts it as caught. Recall matters
most: a sensitive term predicted SAFE is a leak.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel

from mahlas.core.casing import fold
from mahlas.discovery.vocabulary import Vocabulary
from mahlas.llm.classifier import Classifier, TermInput

Prediction = Literal["sensitive", "safe", "unknown"]
Route = Literal["names", "vocab", "model", "review", "unknown"]


class Item(BaseModel):
    term: str
    sensitive: bool
    category: str = "other"
    lang: str = "en"
    contexts: list[str] = []


def load_items(path: Path) -> list[Item]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return [Item.model_validate(x) for x in data["items"]]


@dataclass
class Outcome:
    item: Item
    route: Route
    prediction: Prediction


@dataclass
class EvalReport:
    backend: str
    model: str
    threshold: float
    outcomes: list[Outcome] = field(default_factory=list)
    seconds: float = 0.0
    failed_batches: int = 0
    reviewable_leaks: int = 0
    """Leaked terms a model would review (weakly SAFE): what a model can still catch."""

    def _subset(self, lang: str | None) -> list[Outcome]:
        return [o for o in self.outcomes if lang is None or o.item.lang == lang]

    def recall(self, lang: str | None = None) -> float:
        """Sensitive items that end up pseudonymized (SENSITIVE or UNKNOWN)."""
        sens = [o for o in self._subset(lang) if o.item.sensitive]
        return sum(o.prediction != "safe" for o in sens) / len(sens) if sens else 1.0

    def readable(self, lang: str | None = None) -> float:
        """Safe items that stay readable (predicted SAFE)."""
        safe = [o for o in self._subset(lang) if not o.item.sensitive]
        return sum(o.prediction == "safe" for o in safe) / len(safe) if safe else 1.0

    def precision(self) -> float:
        hidden = [o for o in self.outcomes if o.prediction != "safe"]
        return sum(o.item.sensitive for o in hidden) / len(hidden) if hidden else 1.0

    def unknown_rate(self) -> float:
        return sum(o.prediction == "unknown" for o in self.outcomes) / len(self.outcomes)

    def leaks(self) -> list[Outcome]:
        return [o for o in self.outcomes if o.item.sensitive and o.prediction == "safe"]

    def model_accuracy(self) -> float | None:
        decided = [o for o in self.outcomes if o.route == "model"]
        if not decided:
            return None
        return sum((o.prediction == "sensitive") == o.item.sensitive for o in decided) / len(
            decided
        )

    def markdown_row(self) -> str:
        acc = self.model_accuracy()
        return (
            f"| {date.today().isoformat()} | {self.backend} | {self.model} | {len(self.outcomes)} "
            f"| {self.recall():.1%} | {self.recall('tr'):.1%} | {self.readable():.1%} "
            f"| {self.readable('tr'):.1%} | {self.precision():.1%} | {self.unknown_rate():.1%} "
            f"| {'-' if acc is None else f'{acc:.1%}'} | {len(self.leaks())} "
            f"| {self.failed_batches} | {self.seconds:.0f}s |"
        )


_COLUMNS = [
    "date", "backend", "model", "n", "recall", "recall TR", "readable", "readable TR",
    "precision", "unknown", "model acc.", "leaks", "failed batches", "time",
]  # fmt: skip
RESULTS_HEADER = (
    "# Model results (`mahlas eval`)\n\n"
    "Labeled set: `evals/terms.yaml` (fictional names; EN and TR). The names list and the\n"
    "vocabulary decide first; only terms they leave UNKNOWN, plus rare words in upgrade-only\n"
    "review, reach the model, exactly as in `mahlas scan`. In strict mode an UNKNOWN term is\n"
    "pseudonymized, so **recall** (sensitive terms that end up pseudonymized) counts it as\n"
    "caught. **Leaks** are sensitive terms predicted SAFE. **Readable** is the share of safe\n"
    "terms left in clear text, which is what the model buys.\n\n"
    "Add a row on a machine with a local model:\n"
    "`mahlas eval --backend ollama --model <name> --write`\n\n"
    "| " + " | ".join(_COLUMNS) + " |\n"
    "|" + "---|" * len(_COLUMNS) + "\n"
)


def append_results(path: Path, report: EvalReport) -> None:
    if not path.exists():
        path.write_text(RESULTS_HEADER, encoding="utf-8")
    with path.open("a", encoding="utf-8") as f:
        f.write(report.markdown_row() + "\n")


async def evaluate(
    items: list[Item],
    vocab: Vocabulary,
    classifier: Classifier | None,
    *,
    threshold: float,
    review_below_zipf: float = 4.0,
    backend: str = "null",
    model: str = "rules",
) -> EvalReport:
    t0 = time.monotonic()
    report = EvalReport(backend, model, threshold)
    routed: list[Item] = []
    review: list[Item] = []
    for it in items:
        norm = fold(it.term)
        if vocab.is_name(norm):
            report.outcomes.append(Outcome(it, "names", "sensitive"))
        elif classifier is not None and vocab.is_weak(norm, review_below_zipf):
            review.append(it)
        elif vocab.is_safe(norm):
            report.outcomes.append(Outcome(it, "vocab", "safe"))
        else:
            routed.append(it)
    verdicts = {}
    if classifier is not None and (routed or review):
        asked = [TermInput(i.term, i.contexts) for i in routed + review]
        verdicts = await classifier.classify_terms(asked)
        report.failed_batches = classifier.stats.failed_batches
    for it in review:  # upgrade-only: the model can make a weak word SENSITIVE, nothing else
        v = verdicts.get(fold(it.term))
        upgraded = v is not None and v.sensitive and v.confidence >= threshold
        report.outcomes.append(Outcome(it, "review", "sensitive" if upgraded else "safe"))
    for it in routed:
        v = verdicts.get(fold(it.term))
        if v is None or v.confidence < threshold:
            report.outcomes.append(Outcome(it, "unknown", "unknown"))
        else:
            report.outcomes.append(Outcome(it, "model", "sensitive" if v.sensitive else "safe"))
    report.reviewable_leaks = sum(
        1
        for o in report.leaks()
        if o.route == "vocab" and vocab.is_weak(fold(o.item.term), review_below_zipf)
    )
    report.seconds = time.monotonic() - t0
    return report
