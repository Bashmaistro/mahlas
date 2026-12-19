"""Compound product names in comments and UI texts (ARCHITECTURE §8)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from mahlas.discovery.suspects import drop_public, find_suspects

SCREEN = """// Friends arrive with GlobexTogether
import { Text } from 'react-native';
function UserCard() {
    return <Text style={styles.x}>GlobexTogether</Text>; // UserCard shows it
}
const s = "GlobexTogether soon";
"""


def test_names_in_prose_that_are_no_identifiers() -> None:
    found = dict(find_suspects([("a.tsx", SCREEN), ("b.ts", "// see UserCard, UserCard\n")]))
    assert found == {"GlobexTogether": 3}  # UserCard is an identifier


def test_dependencies_and_rare_mentions_are_left_out() -> None:
    doc = "VisionThing VisionThing OnceOnly"
    assert find_suspects([("a.md", doc)], ["@x/vision-thing"]) == []


class Model:
    name = model = "fake"

    def __init__(self, answer: Any) -> None:
        self.answer = answer

    async def complete_json(self, messages: Any, schema: Any, *, max_tokens: int) -> Any:
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    async def aclose(self) -> None: ...


@pytest.mark.parametrize("answer", [RuntimeError("down"), None, [], {"n0": "yes"}])
def test_names_stay_hidden_without_a_clear_answer(answer: Any) -> None:
    assert asyncio.run(drop_public(Model(answer), ["GlobexTogether"])) == ["GlobexTogether"]


def test_public_names_are_dropped() -> None:
    got = asyncio.run(drop_public(Model({"n0": True, "n1": False}), ["GitHub", "GlobexTogether"]))
    assert got == ["GlobexTogether"]


def test_long_inputs_are_fast() -> None:
    import time

    t0 = time.monotonic()
    find_suspects([("a.ts", "\n" * 50_000 + "x" * 300_000), ("b.ts", "/* " * 20_000)])
    assert time.monotonic() - t0 < 5
