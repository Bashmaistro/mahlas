from __future__ import annotations

from typing import Any

from mahlas.llm.backend import LLMError
from mahlas.llm.classifier import Classifier, TermInput
from mahlas.llm.null import NullBackend


class Scripted:
    """A fake backend: answers from a list (exceptions are raised)."""

    name = "fake"
    model = "fake-1"

    def __init__(self, answers: list[Any]) -> None:
        self.answers = answers
        self.calls: list[list[dict[str, str]]] = []

    async def complete_json(
        self, messages: list[dict[str, str]], schema: dict[str, Any], *, max_tokens: int
    ) -> Any:
        self.calls.append(messages)
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a

    async def aclose(self) -> None:
        return None


def verdict(term: str, sensitive: bool, conf: float = 0.9, cat: str = "org") -> dict[str, Any]:
    return {"term": term, "category": cat, "sensitive": sensitive, "confidence": conf}


async def test_batches_and_maps_by_folded_term() -> None:
    b = Scripted(
        [
            {"results": [verdict("GLOBEX", True), verdict("serilog", False, cat="public_lib")]},
            {"results": [verdict("Initech", True, cat="product"), verdict("Unasked", True)]},
            [verdict("Işıl", True, cat="person")],  # bare list: tolerated
        ]
    )
    c = Classifier(b, batch_size=2, concurrency=1)
    items = [TermInput(t, ["ctx " + t]) for t in ["Globex", "Serilog", "Initech", "loan", "IŞIL"]]
    out = await c.classify_terms(items)
    assert len(b.calls) == 3
    assert out["globex"].sensitive and not out["serilog"].sensitive
    assert "unasked" not in out and "loan" not in out  # model skipped it: stays UNKNOWN
    assert out["işil"].category == "person"
    assert "ctx Globex" in b.calls[0][1]["content"]


async def test_retries_then_fails_closed() -> None:
    b = Scripted([LLMError("x"), {"results": [{"term": "a", "sensitive": "maybe"}]}, {"oops": 1}])
    c = Classifier(b, retries=2)
    assert await c.classify_terms([TermInput("Globex")]) == {}
    assert c.stats.failed_batches == 1 and c.stats.retries == 2

    b = Scripted([{"bad": 1}, {"results": [verdict("Globex", True)]}])
    c = Classifier(b, retries=2)
    assert (await c.classify_terms([TermInput("Globex")]))["globex"].sensitive


async def test_confidence_is_validated() -> None:
    b = Scripted([{"results": [verdict("Globex", True, conf=7.0)]}] * 3)
    assert await Classifier(b).classify_terms([TermInput("Globex")]) == {}


async def test_ner_and_null_backend() -> None:
    b = Scripted([{"entities": [{"text": "Selin", "category": "person", "confidence": 0.9}]}])
    ents = await Classifier(b).extract_entities(["Selin Hanım'a sor"])
    assert [(e.text, e.category) for e in ents] == [("Selin", "person")]
    assert await Classifier(NullBackend()).classify_terms([TermInput("Globex")]) == {}
    assert await Classifier(NullBackend()).extract_entities(["x"]) == []


async def test_concurrency_is_bounded() -> None:
    import asyncio

    active = peak = 0

    class Slow(Scripted):
        async def complete_json(
            self, messages: list[dict[str, str]], schema: dict[str, Any], *, max_tokens: int
        ) -> Any:
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.01)
            active -= 1
            return {"results": []}

    c = Classifier(Slow([]), batch_size=1, concurrency=2)
    await c.classify_terms([TermInput(f"t{i}xx") for i in range(8)])
    assert peak == 2


class BudgetSpy(Scripted):
    def __init__(self) -> None:
        super().__init__([{"entities": []}])
        self.budgets: list[int] = []

    async def complete_json(
        self, messages: list[dict[str, str]], schema: dict[str, Any], *, max_tokens: int
    ) -> Any:
        self.budgets.append(max_tokens)
        return await super().complete_json(messages, schema, max_tokens=max_tokens)


async def test_free_text_budget_leaves_room_for_many_entities() -> None:
    """A real 9B model listed ~30 entities for 8 short texts and the 80-tokens-per-text budget
    cut the JSON in half (deterministic, so retries could not help)."""
    spy = BudgetSpy()
    await Classifier(spy).extract_entities(["a", "b", "c", "d", "e", "f", "g", "h"])
    assert spy.budgets[0] >= 8 * 200
