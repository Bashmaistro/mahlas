"""Rules-only mode: no model. Terms stay UNKNOWN (pseudonymized in strict mode)."""

from __future__ import annotations

from typing import Any

from mahlas.llm.backend import Msg


class NullBackend:
    name = "null"
    model = "rules"

    async def complete_json(
        self, messages: list[Msg], schema: dict[str, Any], *, max_tokens: int
    ) -> Any:
        return None

    async def aclose(self) -> None:
        return None
