from __future__ import annotations

import json
import shutil
from pathlib import Path

import httpx
import pytest
import respx
from typer.testing import CliRunner

from mahlas.audit.log import AuditLog
from mahlas.cli import app
from tests.e2e.test_proxy_canary import CANARIES, UPSTREAM, claude_like_request, make_client

FIXTURE = Path(__file__).parent.parent / "fixtures" / "repos" / "globex-loans"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    dst = tmp_path / "globex-loans"
    shutil.copytree(FIXTURE, dst)
    return dst


@respx.mock
async def test_inspect_last_shows_local_vs_sent(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = make_client(repo)
    respx.post(f"{UPSTREAM}/v1/messages").mock(
        return_value=httpx.Response(200, json={"type": "message", "content": []})
    )
    async with client:
        assert (
            await client.post("/v1/messages", json=claude_like_request(repo, stream=False))
        ).status_code == 200

    kept = AuditLog(repo / ".mahlas" / "audit").kept()
    assert len(kept) == 1
    raw = kept[0].read_text(encoding="utf-8")
    for c in CANARIES:  # the kept payload is exactly what left the machine
        assert c not in raw, c

    monkeypatch.chdir(repo)
    r = CliRunner().invoke(app, ["inspect", "last", "--diff"])
    assert r.exit_code == 0, r.output
    out = r.output
    assert "leak guard pass" in out
    assert "GlobexLoanInterestCalculator" in out  # local view, rebuilt from the vault
    assert "(secret, not stored)" in out and "Kx9!fake-Pass" not in out  # secrets never on disk
    assert "local:" in out and "sent:" in out
    r = CliRunner().invoke(app, ["inspect", "list"])
    assert json.loads(kept[0].read_text())["meta"]["id"] in r.output


def test_ring_keeps_last_n(tmp_path: Path) -> None:
    log = AuditLog(tmp_path, keep_last=2)
    for i in range(5):
        log.write({"id": f"r{i}"}, b'{"messages": []}')
    kept = log.kept()
    assert [json.loads(p.read_text())["meta"]["id"] for p in kept] == ["r3", "r4"]


def test_inspect_without_requests(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    r = CliRunner().invoke(app, ["inspect"])
    assert r.exit_code == 1 and "no kept request" in r.output
