"""OpenAI-compatible chat completions: Ollama /v1, llama.cpp server, LM Studio, vLLM,
LocalAI, Jan, KoboldCpp (ARCHITECTURE §9.1)."""

from __future__ import annotations

from typing import Any

import httpx

from mahlas.llm.backend import LLMError, Msg, repair_json


class OpenAICompatBackend:
    name = "openai_compat"

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        api_key: str | None = None,
        timeout: float = 300.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.model = model
        headers = {"authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = client or httpx.AsyncClient(
            base_url=base_url.rstrip("/"), headers=headers, timeout=timeout
        )
        # Downgrade once if the server rejects structured output.
        self._format: str = "json_schema"

    def _response_format(self, schema: dict[str, Any]) -> dict[str, Any] | None:
        if self._format == "json_schema":
            return {"type": "json_schema", "json_schema": {"name": "result", "schema": schema}}
        if self._format == "json_object":
            return {"type": "json_object"}
        return None

    async def complete_json(
        self, messages: list[Msg], schema: dict[str, Any], *, max_tokens: int
    ) -> Any:
        while True:
            body: dict[str, Any] = {
                "model": self.model,
                "messages": messages,
                "temperature": 0,
                "max_tokens": max_tokens,
            }
            fmt = self._response_format(schema)
            if fmt:
                body["response_format"] = fmt
            try:
                r = await self._client.post("/chat/completions", json=body)
            except httpx.HTTPError as e:
                raise LLMError(f"{self.name}: {type(e).__name__}") from e
            if r.status_code in (400, 422) and self._format != "none":
                self._format = "json_object" if self._format == "json_schema" else "none"
                continue
            if r.status_code >= 400:
                raise LLMError(f"{self.name}: HTTP {r.status_code}")
            try:
                content = r.json()["choices"][0]["message"]["content"]
            except (ValueError, KeyError, IndexError, TypeError) as e:
                raise LLMError(f"{self.name}: unexpected response shape") from e
            return repair_json(content or "")

    async def aclose(self) -> None:
        await self._client.aclose()
