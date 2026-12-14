"""Canary E2E: a Claude Code-like session over the synthetic repo, through the real
proxy app, with upstream mocked (ARCHITECTURE §13 "Leak / canary", "Edit exactness")."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from mahlas.config import Config, ProxyConfig
from mahlas.engine import build_pipeline
from mahlas.proxy.anthropic.pipeline import AnthropicPipeline
from mahlas.proxy.anthropic.sse import serialize
from mahlas.proxy.app import create_app

FIXTURE = Path(__file__).parent.parent / "fixtures" / "repos" / "globex-loans"
UPSTREAM = "https://upstream.test"
CANARIES = [
    "Globex", "globex", "GLOBEX", "Kasırga", "kasırga", "KASIRGA", "Initech", "Işıl", "isil.yilmaz",
    "globex-internal", "Kx9!fake-Pass", "init_7f3a9c2e5b1d4f6a8c0e2b4d6f8a0c2e",
    "532 123 45 67", "TR33 0006", "10.20.30.40", "10.20.30.41", "GLX-20481",
]  # fmt: skip


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    dst = tmp_path / "globex-loans"
    shutil.copytree(FIXTURE, dst)
    return dst


def files(repo: Path) -> dict[str, str]:
    return {
        str(p.relative_to(repo)): p.read_text(encoding="utf-8")
        for p in sorted(repo.rglob("*"))
        if p.is_file() and ".mahlas" not in p.parts
    }


def claude_like_request(repo: Path, stream: bool) -> dict[str, Any]:
    """Shaped like Claude Code traffic: env info, CLAUDE.md-ish text, Read results."""
    msgs: list[dict[str, Any]] = [
        {"role": "user", "content": "Rename KASIRGA_FLAG in the Globex calculator"}
    ]
    for i, (name, text) in enumerate(files(repo).items()):
        numbered = "".join(
            f"{n + 1:>6}\t{line}" for n, line in enumerate(text.splitlines(keepends=True))
        )
        tid = f"toolu_{i}"
        msgs.append(
            {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": tid,
                        "name": "Read",
                        "input": {"file_path": str(repo / name)},
                    }
                ],
            }
        )
        msgs.append(
            {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": tid, "content": numbered}],
            }
        )
    return {
        "model": "claude-x",
        "max_tokens": 1000,
        "stream": stream,
        "system": [{"type": "text", "text": f"Working directory: {repo}\nGit user: Işıl Yılmaz"}],
        "messages": msgs,
    }


def make_client(repo: Path) -> tuple[httpx.AsyncClient, AnthropicPipeline]:
    pipe = build_pipeline(repo, Config())
    app = create_app(
        ProxyConfig(upstream=UPSTREAM), pipeline=pipe, client=httpx.AsyncClient(base_url=UPSTREAM)
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://proxy"), pipe


def edit_response(pipe: AnthropicPipeline, repo: Path) -> tuple[dict[str, Any], str, str]:
    """What Claude would answer, written in pseudonyms, as it saw the file."""
    t = pipe.t
    real = (repo / "src/Globex.Loans/GlobexLoanInterestCalculator.cs").read_text(encoding="utf-8")
    seen = t.forward(real)
    old_seen = next(line for line in seen.splitlines() if "_FLAG" in line)
    new_seen = old_seen.replace("_FLAG", "_FEATURE_FLAG")
    path_seen = t.forward(str(repo / "src/Globex.Loans/GlobexLoanInterestCalculator.cs"))
    return {"file_path": path_seen, "old_string": old_seen, "new_string": new_seen}, real, path_seen


@respx.mock
async def test_canary_session_non_stream(repo: Path) -> None:
    client, pipe = make_client(repo)
    edit_input, real, _ = edit_response(pipe, repo)
    resp = {
        "type": "message",
        "content": [
            {
                "type": "text",
                "text": f"Renaming in {pipe.t.forward('GlobexLoanInterestCalculator')}.",
            },
            {"type": "tool_use", "id": "toolu_9", "name": "Edit", "input": edit_input},
        ],
    }
    route = respx.post(f"{UPSTREAM}/v1/messages").mock(return_value=httpx.Response(200, json=resp))
    async with client:
        r = await client.post("/v1/messages", json=claude_like_request(repo, stream=False))
    assert r.status_code == 200, r.text

    egress = route.calls.last.request.content.decode("utf-8")
    for c in CANARIES:  # I6
        assert c not in egress, c
    assert "Contoso" in egress  # safe term stays readable

    out = r.json()
    assert out["content"][0]["text"] == "Renaming in GlobexLoanInterestCalculator."
    edit = out["content"][1]["input"]
    assert edit["file_path"] == str(repo / "src/Globex.Loans/GlobexLoanInterestCalculator.cs")
    assert real.count(edit["old_string"]) == 1
    patched = real.replace(edit["old_string"], edit["new_string"])
    assert "KASIRGA_FEATURE_FLAG" in patched and patched.count("\n") == real.count("\n")

    audit = list((repo / ".mahlas" / "audit").glob("*.jsonl"))
    log = audit[0].read_text(encoding="utf-8")
    assert '"leak_guard": "pass"' in log
    for c in CANARIES:
        assert c not in log


@respx.mock
async def test_canary_session_stream(repo: Path) -> None:
    client, pipe = make_client(repo)
    edit_input, real, _ = edit_response(pipe, repo)
    text = pipe.t.forward("Kasırga flag lives in GlobexLoanInterestCalculator.")
    tool_json = json.dumps(edit_input, ensure_ascii=False)
    events = [serialize("message_start", {"type": "message_start", "message": {"id": "m"}})]
    events.append(
        serialize(
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
        )
    )
    for i in range(0, len(text), 3):
        events.append(
            serialize(
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": text[i : i + 3]},
                },
            )
        )
    events.append(serialize("content_block_stop", {"type": "content_block_stop", "index": 0}))
    events.append(
        serialize(
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "tool_use", "id": "t", "name": "Edit", "input": {}},
            },
        )
    )
    for i in range(0, len(tool_json), 7):
        events.append(
            serialize(
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": 1,
                    "delta": {"type": "input_json_delta", "partial_json": tool_json[i : i + 7]},
                },
            )
        )
    events.append(serialize("content_block_stop", {"type": "content_block_stop", "index": 1}))
    events.append(serialize("message_stop", {"type": "message_stop"}))
    respx.post(f"{UPSTREAM}/v1/messages").mock(
        return_value=httpx.Response(
            200, content=b"".join(events), headers={"content-type": "text/event-stream"}
        )
    )
    async with client:
        r = await client.post("/v1/messages", json=claude_like_request(repo, stream=True))
    body = r.content.decode("utf-8")
    texts, partial = [], ""
    for block in body.split("\n\n"):
        for line in block.splitlines():
            if line.startswith("data: "):
                d = json.loads(line[6:])
                if d.get("type") == "content_block_delta":
                    if d["delta"]["type"] == "text_delta":
                        texts.append(d["delta"]["text"])
                    elif d["delta"]["type"] == "input_json_delta":
                        partial += d["delta"]["partial_json"]
    assert "".join(texts) == "Kasırga flag lives in GlobexLoanInterestCalculator."
    edit = json.loads(partial)
    assert real.count(edit["old_string"]) == 1


@respx.mock
async def test_count_tokens_is_transformed(repo: Path) -> None:
    client, _ = make_client(repo)
    route = respx.post(f"{UPSTREAM}/v1/messages/count_tokens").mock(
        return_value=httpx.Response(200, json={"input_tokens": 42})
    )
    async with client:
        r = await client.post(
            "/v1/messages/count_tokens", json=claude_like_request(repo, stream=False)
        )
    assert r.json() == {"input_tokens": 42}
    egress = route.calls.last.request.content.decode("utf-8")
    for c in CANARIES:
        assert c not in egress, c


@respx.mock
async def test_fail_closed_on_internal_error(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, pipe = make_client(repo)

    def boom(text: str) -> list[tuple[str, str | None]]:
        raise RuntimeError("bug")

    monkeypatch.setattr(pipe.t, "forward_segments", boom)
    route = respx.post(f"{UPSTREAM}/v1/messages").mock(return_value=httpx.Response(200, json={}))
    async with client:
        r = await client.post("/v1/messages", json=claude_like_request(repo, stream=False))
    assert r.status_code == 500 and r.json()["error"]["type"] == "api_error"
    assert not route.called  # never forwards untransformed content


@respx.mock
async def test_leak_guard_blocks_before_upstream(repo: Path) -> None:
    client, _ = make_client(repo)
    route = respx.post(f"{UPSTREAM}/v1/messages").mock(return_value=httpx.Response(200, json={}))
    body = claude_like_request(repo, stream=False)
    body["messages"][1]["content"][0]["input"] = {"GlobexOverride": True}  # sensitive key
    async with client:
        r = await client.post("/v1/messages", json=body)
    assert r.status_code == 400
    assert "leak guard" in r.json()["error"]["message"]
    assert "globex" not in r.json()["error"]["message"].lower()
    assert not route.called
