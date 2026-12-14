from __future__ import annotations

import shutil
from pathlib import Path

import httpx
import pytest
import respx

from mahlas.config import Config, ProxyConfig
from mahlas.engine import build_pipeline
from mahlas.proxy.app import create_app
from mahlas.proxy.dashboard import Dashboard
from tests.e2e.test_proxy_canary import claude_like_request

FIXTURE = Path(__file__).parent.parent / "fixtures" / "repos" / "globex-loans"
UP = "https://upstream.test"
TOKEN = "t0k3n-for-tests"


@pytest.fixture
def setup(tmp_path: Path) -> tuple[httpx.AsyncClient, Path]:
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE, repo)
    pipe = build_pipeline(repo, Config())
    dash = Dashboard(pipe.t, repo / ".mahlas" / "audit", TOKEN)
    app = create_app(
        ProxyConfig(upstream=UP),
        pipeline=pipe,
        client=httpx.AsyncClient(base_url=UP),
        dashboard=dash,
    )
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8787"
    )
    return client, repo


@respx.mock
async def test_dashboard_access_control(setup: tuple[httpx.AsyncClient, Path]) -> None:
    client, _ = setup
    upstream = respx.route(host="upstream.test").mock(return_value=httpx.Response(200))
    async with client as c:
        assert (await c.get("/_mahlas/")).status_code == 403
        assert (await c.get("/_mahlas/?token=wrong")).status_code == 403
        assert (await c.get("/_mahlas/api/mappings")).status_code == 403
        # DNS rebinding: a page on another origin that resolves to 127.0.0.1.
        r = await c.get(f"/_mahlas/?token={TOKEN}", headers={"host": "evil.example:8787"})
        assert r.status_code == 403
        r = await c.get(f"/_mahlas/?token={TOKEN}")
        assert r.status_code == 200 and "<title>mahlas</title>" in r.text
        assert "default-src 'none'" in r.headers["content-security-policy"]
        cookie = r.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie and "path=/_mahlas" in cookie
        assert (await c.get("/_mahlas/api/summary")).status_code == 200  # cookie now set
    assert not upstream.called  # never forwarded upstream


@respx.mock
async def test_dashboard_shows_requests_and_mappings(setup: tuple[httpx.AsyncClient, Path]) -> None:
    client, repo = setup
    respx.post(f"{UP}/v1/messages").mock(
        return_value=httpx.Response(200, json={"type": "message", "content": []})
    )
    async with client as c:
        await c.post("/v1/messages", json=claude_like_request(repo, stream=False))
        s = (await c.get("/_mahlas/api/summary", params={"token": TOKEN})).json()
        assert s["requests"] == 1 and s["blocked"] == 0
        assert s["replacements"]["term"] > 0 and s["replacements"]["secret"] > 0
        reqs = (await c.get("/_mahlas/api/requests", params={"token": TOKEN})).json()
        assert reqs[0]["leak_guard"] == "pass" and "egress" not in reqs[0]
        m = (await c.get("/_mahlas/api/mappings", params={"token": TOKEN})).json()
    globex = next(t for t in m["terms"] if t["term"] == "globex")
    assert globex["source"] == "user" and any(o == "Globex" for o, _ in globex["surfaces"])
    assert any(f["kind"] == "email" for f in m["fakes"])
    assert m["secrets"] >= 1
    assert "Kx9!fake-Pass" not in str(m)  # secret values are never exposed
