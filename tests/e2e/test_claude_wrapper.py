"""`mahlas claude` end to end with a fake `claude` and a fake upstream (no network, no real Claude Code)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from typer.testing import CliRunner

from mahlas.cli import app
from mahlas.proxy.server import ProxyServer

FAKE_CLAUDE = """#!{python}
import json, os, sys, urllib.request
out = {{"argv": sys.argv[1:], "base_url": os.environ["ANTHROPIC_BASE_URL"],
        "nonessential": os.environ.get("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC")}}
body = json.dumps({{"model": "m", "max_tokens": 5,
                   "messages": [{{"role": "user", "content": "Fix GlobexLoanService in Kasırga"}}]}}).encode()
req = urllib.request.Request(out["base_url"] + "/v1/messages", data=body,
                             headers={{"content-type": "application/json", "x-api-key": "k"}})
out["reply"] = json.loads(urllib.request.urlopen(req).read())["content"][0]["text"]
open({out!r}, "w", encoding="utf-8").write(json.dumps(out))
sys.exit(3)
"""


def make_fake_claude(tmp_path: Path, out: Path) -> Path:
    """A runnable fake `claude`: a shebang script on POSIX, a .cmd launcher on Windows."""
    script = tmp_path / "fake_claude.py"
    script.write_text(FAKE_CLAUDE.format(python=sys.executable, out=str(out)), encoding="utf-8")
    if sys.platform != "win32":
        script.chmod(0o755)
        return script
    launcher = tmp_path / "fake-claude.cmd"
    launcher.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
    return launcher


@pytest.fixture
def upstream() -> tuple[str, list[dict[str, object]]]:
    seen: list[dict[str, object]] = []

    async def messages(request: Request) -> JSONResponse:
        body = await request.json()
        seen.append(body)
        echoed = body["messages"][0]["content"]  # the model answers in the words it saw
        return JSONResponse(
            {"type": "message", "content": [{"type": "text", "text": f"Done: {echoed}"}]}
        )

    server = ProxyServer(Starlette(routes=[Route("/v1/messages", messages, methods=["POST"])]))
    server.start()
    yield server.url, seen  # type: ignore[misc]
    server.stop()


def test_wrapper_runs_claude_through_the_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, upstream: tuple[str, list[dict[str, object]]]
) -> None:
    url, seen = upstream
    (tmp_path / "mahlas.toml").write_text(f'[proxy]\nupstream = "{url}"\n', encoding="utf-8")
    (tmp_path / ".mahlas").mkdir()
    (tmp_path / ".mahlas" / "terms.yaml").write_text(
        "sensitive:\n  - {term: Globex, category: org}\n  - {term: Kasırga, category: codename}\n",
        encoding="utf-8",
    )
    out = tmp_path / "out.json"
    fake = make_fake_claude(tmp_path, out)
    monkeypatch.chdir(tmp_path)

    r = CliRunner().invoke(
        app,
        ["claude", "--claude-bin", str(fake), "--mahlas-no-scan", "-p", "hello", "--model", "x"],
    )
    assert r.exit_code == 3, r.output  # the child's exit code is passed through
    result = json.loads(out.read_text())
    assert result["argv"] == ["-p", "hello", "--model", "x"]
    assert result["base_url"].startswith("http://127.0.0.1:")
    assert result["nonessential"] == "1"
    sent = json.dumps(seen[0], ensure_ascii=False)
    assert "Globex" not in sent and "Kasırga" not in sent
    assert result["reply"] == "Done: Fix GlobexLoanService in Kasırga"


def test_wrapper_without_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path))
    # find_claude also looks in the installers' usual places (~/.local/bin, ...), so an
    # empty PATH alone no longer means "no claude": isolate HOME too.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("MAHLAS_CLAUDE_BIN", raising=False)
    from mahlas.wrapper import claude_fallbacks

    if any(p.exists() for p in claude_fallbacks()):
        pytest.skip("a system-wide claude is installed outside HOME")
    r = CliRunner().invoke(app, ["claude"])
    assert r.exit_code == 127


def test_staleness(tmp_path: Path) -> None:
    import os
    import time

    from mahlas.discovery.scanner import Scanner
    from mahlas.discovery.vocabulary import get_vocabulary
    from mahlas.vault.store import Vault
    from mahlas.wrapper import scan_staleness

    (tmp_path / "a.py").write_text("x = 1\n")
    vault = Vault(tmp_path / ".mahlas" / "vault.db")
    assert scan_staleness(tmp_path, vault).never_scanned
    Scanner(tmp_path, vault, get_vocabulary()).run()
    future = time.time() + 5
    os.utime(tmp_path / "a.py", (future, future))
    # Outside git there is no file list; inside git, the touched file would count.
    st = scan_staleness(tmp_path, vault)
    assert not st.never_scanned
    vault.close()
