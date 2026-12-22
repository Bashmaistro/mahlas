"""The window's Content-Security-Policy: strict, except the one thing pywebview needs."""

from __future__ import annotations

import re

from mahlas.ui.webapp import WEB


def policy() -> dict[str, list[str]]:
    html = (WEB / "index.html").read_text(encoding="utf-8")
    m = re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', html)
    assert m, "the page must carry a CSP"
    out: dict[str, list[str]] = {}
    for part in m.group(1).split(";"):
        words = part.split()
        if words:
            out[words[0]] = words[1:]
    return out


def test_eval_is_allowed_for_the_pywebview_bridge() -> None:
    # Found on macOS: WebKit applies the page CSP to pywebview's evaluate_js (an eval),
    # so no Python call ever returned and the window stayed empty.
    assert "'unsafe-eval'" in policy()["script-src"]


def test_everything_else_stays_strict() -> None:
    p = policy()
    assert p["default-src"] == ["'none'"]
    assert p["script-src"] == ["'self'", "'unsafe-eval'"]  # no inline scripts, no remote ones
    assert p["connect-src"] == ["'none'"]
    assert p["base-uri"] == ["'none'"] and p["form-action"] == ["'none'"]
    assert "'unsafe-inline'" not in sum(p.values(), [])
