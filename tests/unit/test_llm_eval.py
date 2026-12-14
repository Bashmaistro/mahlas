from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mahlas.discovery.llm_pass import refine
from mahlas.discovery.scanner import Scanner
from mahlas.discovery.vocabulary import get_vocabulary
from mahlas.llm.classifier import Classifier
from mahlas.llm.evaluate import append_results, evaluate, load_items
from mahlas.vault.store import Vault

DATASET = Path(__file__).parent.parent.parent / "evals" / "terms.yaml"


class Oracle:
    """A perfect fake model that knows the labels (to test routing, not models)."""

    name = "fake"
    model = "oracle"

    def __init__(self, labels: dict[str, tuple[bool, str]]) -> None:
        self.labels = labels
        self.seen: list[str] = []

    async def complete_json(
        self, messages: list[dict[str, str]], schema: dict[str, Any], *, max_tokens: int
    ) -> Any:
        terms = [x["term"] for x in json.loads(messages[1]["content"])]
        self.seen += terms
        return {
            "results": [
                {
                    "term": t,
                    "sensitive": self.labels[t][0],
                    "category": self.labels[t][1],
                    "confidence": 0.9,
                }
                for t in terms
            ]
        }

    async def aclose(self) -> None:
        return None


def test_dataset_is_well_formed() -> None:
    items = load_items(DATASET)
    assert len(items) >= 100
    assert len({i.term.lower() for i in items}) == len(items)
    assert all(i.contexts for i in items)


async def test_rules_baseline_and_oracle_routing(tmp_path: Path) -> None:
    items = load_items(DATASET)
    vocab = get_vocabulary()
    rules = await evaluate(items, vocab, None, threshold=0.7)
    assert rules.unknown_rate() > 0.3 and rules.leaks()
    assert rules.reviewable_leaks > 0

    oracle = Oracle({i.term: (i.sensitive, i.category) for i in items})
    best = await evaluate(
        items, vocab, Classifier(oracle), threshold=0.7, backend="fake", model="oracle"
    )
    # A perfect model catches every reviewable leak; what is left are common words
    # (Zipf >= 4.0) that only terms.yaml can protect.
    assert len(best.leaks()) == len(rules.leaks()) - rules.reviewable_leaks
    assert {o.item.term for o in best.leaks()} <= {"Ege", "Ersoy"}
    assert best.recall() > rules.recall() and best.readable() > rules.readable()
    assert best.model_accuracy() == 1.0
    out = tmp_path / "results.md"
    append_results(out, rules)
    append_results(out, best)
    text = out.read_text()
    assert text.count("| fake | oracle |") == 1 and text.count("| null | rules |") == 1


async def test_scan_reviews_weak_words_upgrade_only(tmp_path: Path) -> None:
    (tmp_path / "flags.py").write_text("POYRAZ_ENABLED = True  # Poyraz phase 2\nGEBZE_DEPO = 4\n")
    vault = Vault(tmp_path / ".mahlas" / "vault.db")
    scanner = Scanner(tmp_path, vault, get_vocabulary())
    report = scanner.run()
    d = {x.norm: x for x in report.decisions}
    assert (d["poyraz"].decision, d["poyraz"].source) == ("safe", "vocab-weak")
    assert (d["gebze"].decision, d["gebze"].source) == ("safe", "vocab-weak")
    # The model says Poyraz is a codename and (wrongly) that Gebze is safe: only upgrades apply.
    oracle = Oracle(
        {"POYRAZ": (True, "codename"), "Poyraz": (True, "codename"), "GEBZE": (False, "location")}
    )
    await refine(scanner, report, Classifier(oracle), threshold=0.7, doc_paths=[])
    d = {x.norm: x for x in report.decisions}
    assert (d["poyraz"].decision, d["poyraz"].source) == ("sensitive", "llm")
    assert (d["gebze"].decision, d["gebze"].source) == ("safe", "vocab-weak")
    vault.close()
