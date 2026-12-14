"""Local, read-only dashboard at ``/_mahlas/`` (ARCHITECTURE §12).

It shows the real mapping (original <-> pseudonym), so it is locked down:
- a random token per run, printed at startup; the first visit trades it for a
  ``SameSite=Strict`` HttpOnly cookie;
- the ``Host`` header must be a loopback name, which defeats DNS rebinding from
  a web page;
- no external resources (strict CSP), never forwarded upstream.
"""

from __future__ import annotations

import hmac
import json
import time
from collections import Counter
from importlib import resources
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from mahlas.core.casing import fold
from mahlas.core.transform import UNKNOWN_SOURCE, Transformer

PREFIX = "/_mahlas"
COOKIE = "mahlas_dashboard"
LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})
CSP = (
    "default-src 'none'; script-src 'self' 'unsafe-inline'; "
    "style-src 'unsafe-inline'; connect-src 'self'"
)


class Dashboard:
    def __init__(
        self, t: Transformer, audit_dir: Path, token: str, *, mode: str = "strict"
    ) -> None:
        self.t = t
        self.audit_dir = audit_dir
        self.token = token
        self.mode = mode
        self.started = time.time()

    # ------------------------------------------------------------ access control

    def _host_ok(self, request: Request) -> bool:
        host = request.headers.get("host", "")
        name = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
        return name in LOOPBACK

    def _authorized(self, request: Request) -> bool:
        given = request.query_params.get("token") or request.cookies.get(COOKIE) or ""
        return hmac.compare_digest(given.encode(), self.token.encode())

    def _guard(self, request: Request) -> Response | None:
        if not self._host_ok(request):
            return JSONResponse({"error": "forbidden host"}, status_code=403)
        if not self._authorized(request):
            return JSONResponse({"error": "missing or wrong token"}, status_code=403)
        return None

    # ------------------------------------------------------------ data

    def audit_entries(self, since: float | None = None, limit: int = 200) -> list[dict[str, Any]]:
        files = sorted(self.audit_dir.glob("*.jsonl")) if self.audit_dir.exists() else []
        out: list[dict[str, Any]] = []
        for f in reversed(files[-2:]):  # today and yesterday is plenty
            for line in reversed(f.read_text(encoding="utf-8").splitlines()):
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if since is not None and e.get("time", 0) < since:
                    continue
                e.pop("egress", None)  # payloads stay on disk; the page shows counts
                out.append(e)
                if len(out) >= limit:
                    return out
        return out

    def summary(self) -> dict[str, Any]:
        entries = self.audit_entries(since=self.started, limit=100_000)
        repl: Counter[str] = Counter()
        for e in entries:
            repl.update(e.get("replacements") or {})
        sources = Counter(i.source for i in self.t.terms.values())
        return {
            "started": self.started,
            "mode": self.mode,
            "requests": len(entries),
            "blocked": sum(e.get("leak_guard") == "blocked" for e in entries),
            "replacements": dict(repl),
            "terms": {k: v for k, v in sources.items() if k != UNKNOWN_SOURCE},
            "unknown_terms": sources.get(UNKNOWN_SOURCE, 0),
            "aliases": len(self.t.by_alias),
            "fakes": len(self.t.fake_f2o),
            "secrets_in_memory": len(self.t.secrets),
            "learned_safe": len(self.t.learned_safe),
        }

    def mappings(self) -> dict[str, Any]:
        by_term: dict[str, list[list[str]]] = {}
        for original, alias in self.t.o2a.items():
            by_term.setdefault(fold(original), []).append([original, alias])
        terms = [
            {
                "term": norm,
                "category": info.category,
                "source": info.source,
                "mode": info.mode,
                "surfaces": sorted(by_term.get(norm, [])),
            }
            for norm, info in sorted(self.t.terms.items())
        ]
        fakes = [
            {"kind": kind, "original": original, "fake": fake}
            for (kind, original), fake in sorted(self.t.fake_o2f.items())
        ]
        return {"terms": terms, "fakes": fakes, "secrets": len(self.t.secrets)}

    # ------------------------------------------------------------ routes

    async def index(self, request: Request) -> Response:
        denied = self._guard(request)
        if denied:
            return denied
        resp = HTMLResponse(
            _page(), headers={"content-security-policy": CSP, "cache-control": "no-store"}
        )
        if request.query_params.get("token"):
            resp.set_cookie(COOKIE, self.token, httponly=True, samesite="strict", path=PREFIX)
        return resp

    async def api(self, request: Request) -> Response:
        denied = self._guard(request)
        if denied:
            return denied
        what = request.path_params["what"]
        if what == "summary":
            data: Any = self.summary()
        elif what == "requests":
            data = self.audit_entries(limit=int(request.query_params.get("limit", "100")))
        elif what == "mappings":
            data = self.mappings()
        else:
            return JSONResponse({"error": "not found"}, status_code=404)
        return JSONResponse(data, headers={"cache-control": "no-store"})

    def routes(self) -> list[Route]:
        return [
            Route(f"{PREFIX}/", self.index, methods=["GET"]),
            Route(f"{PREFIX}/api/{{what}}", self.api, methods=["GET"]),
        ]


def _page() -> str:
    return resources.files("mahlas.proxy").joinpath("dashboard.html").read_text(encoding="utf-8")
