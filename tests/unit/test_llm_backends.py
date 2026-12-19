from __future__ import annotations

import json

import httpx
import pytest
import respx

from mahlas.llm.backend import LLMError, check_local, make_backend, repair_json
from mahlas.llm.null import NullBackend
from mahlas.llm.ollama import OllamaBackend
from mahlas.llm.openai_compat import OpenAICompatBackend

SCHEMA = {"type": "object"}
MSGS = [{"role": "user", "content": "hi"}]


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:11434/v1",
        "http://[::1]:8080",
        "http://10.0.0.7:1234",
        "http://192.168.1.20:11434",
    ],
)
def test_locality_guard_allows_private(url: str) -> None:
    check_local(url)


def test_locality_guard_refuses_public() -> None:
    with pytest.raises(LLMError, match="public address"):
        check_local("http://8.8.8.8/v1")
    check_local("http://8.8.8.8/v1", allow_remote=True)
    with pytest.raises(LLMError):
        make_backend("openai_compat", "http://8.8.8.8/v1", "m")


def test_make_backend_requires_model_and_known_name() -> None:
    assert isinstance(make_backend("null", "", ""), NullBackend)
    with pytest.raises(LLMError, match="no LLM model"):
        make_backend("ollama", "http://127.0.0.1:11434", "")
    with pytest.raises(LLMError, match="unknown"):
        make_backend("gpt", "http://127.0.0.1:1", "m")


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ('{"a": 1}', {"a": 1}),
        ('```json\n{"a": [1, 2,]}\n```', {"a": [1, 2]}),
        ('Sure! Here you go: {"a": {"b": 2,},} Hope it helps.', {"a": {"b": 2}}),
        ("[1, 2, 3]", [1, 2, 3]),
    ],
)
def test_repair_json(text: str, value: object) -> None:
    assert repair_json(text) == value


def test_repair_json_gives_up() -> None:
    with pytest.raises(LLMError):
        repair_json("no json here")
    with pytest.raises(LLMError):
        repair_json("{broken: ")


def _chat(content: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


@respx.mock
async def test_openai_compat_downgrades_response_format() -> None:
    route = respx.post("http://127.0.0.1:1234/v1/chat/completions")
    route.side_effect = [
        httpx.Response(400, json={"error": "response_format"}),
        _chat('{"ok": true}'),
    ]
    b = OpenAICompatBackend("http://127.0.0.1:1234/v1", "local-model")
    assert await b.complete_json(MSGS, SCHEMA, max_tokens=10) == {"ok": True}
    first, second = (json.loads(c.request.content) for c in route.calls)
    assert first["response_format"]["type"] == "json_schema"
    assert second["response_format"] == {"type": "json_object"}
    assert second["temperature"] == 0 and second["model"] == "local-model"
    await b.aclose()


@respx.mock
async def test_openai_compat_errors() -> None:
    respx.post("http://127.0.0.1:1234/v1/chat/completions").mock(return_value=httpx.Response(500))
    b = OpenAICompatBackend("http://127.0.0.1:1234/v1", "m")
    with pytest.raises(LLMError, match="HTTP 500"):
        await b.complete_json(MSGS, SCHEMA, max_tokens=10)


@respx.mock
async def test_ollama_native_sends_schema() -> None:
    route = respx.post("http://127.0.0.1:11434/api/chat").mock(
        return_value=httpx.Response(200, json={"message": {"content": '{"x": 1}'}})
    )
    b = OllamaBackend("http://127.0.0.1:11434/v1", "qwen")
    assert await b.complete_json(MSGS, {"type": "object", "title": "T"}, max_tokens=5) == {"x": 1}
    sent = json.loads(route.calls.last.request.content)
    assert sent["format"] == {"type": "object", "title": "T"}
    assert sent["stream"] is False and sent["options"] == {
        "temperature": 0,
        "num_predict": 5,
        "num_ctx": 32768,  # the default cuts a full batch
    }


@respx.mock
async def test_ollama_disables_thinking() -> None:
    """Thinking models spend the num_predict budget on reasoning and truncate the JSON
    (found with a real thinking model: every batch failed). Classification needs no thinking."""
    route = respx.post("http://127.0.0.1:11434/api/chat").mock(
        return_value=httpx.Response(200, json={"message": {"content": '{"x": 1}'}})
    )
    b = OllamaBackend("http://127.0.0.1:11434", "any")
    await b.complete_json(MSGS, {"type": "object"}, max_tokens=5)
    assert json.loads(route.calls.last.request.content)["think"] is False
