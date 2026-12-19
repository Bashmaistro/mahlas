"""Ollama native ``/api/chat`` with ``format: <schema>`` (ARCHITECTURE §9.1)."""

from __future__ import annotations

from typing import Any

import httpx

from mahlas.llm.backend import LLMError, Msg, repair_json

NUM_CTX = 32768


class OllamaBackend:
    name = "ollama"

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        timeout: float = 300.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.model = model
        base = base_url.rstrip("/").removesuffix("/v1")
        self._client = client or httpx.AsyncClient(base_url=base, timeout=timeout)

    async def complete_json(
        self, messages: list[Msg], schema: dict[str, Any], *, max_tokens: int
    ) -> Any:
        body = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "think": False,  # thinking models would eat num_predict and truncate the JSON
            "format": schema,
            "options": {
                "temperature": 0,
                "num_predict": max_tokens,
                # Ollama's default (4096 on a 12 GB card) cuts or rejects a full batch.
                "num_ctx": NUM_CTX,
            },
        }
        try:
            r = await self._client.post("/api/chat", json=body)
        except httpx.HTTPError as e:
            raise LLMError(f"ollama: {type(e).__name__}") from e
        if r.status_code >= 400:
            raise LLMError(f"ollama: HTTP {r.status_code}")
        try:
            content = r.json()["message"]["content"]
        except (ValueError, KeyError, TypeError) as e:
            raise LLMError("ollama: unexpected response shape") from e
        return repair_json(content or "")

    async def aclose(self) -> None:
        await self._client.aclose()
