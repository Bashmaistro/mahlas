"""Shared pieces of the agent benchmarks: run `claude -p` directly or through `mahlas claude`,
and measure how much of a text mahlas hides (the real proxy transform, no network).

Set CLAUDE_BIN to the Claude Code executable. Each call is a fresh headless session with a clean
environment, so the session that runs the benchmark is never pointed at the proxy.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from mahlas.config import Config
from mahlas.engine import build_pipeline

REPO = Path(__file__).resolve().parents[1]
# "passthrough": the same client setup as through mahlas, but nothing is pseudonymized
# (`mahlas serve --passthrough` at PASSTHROUGH_URL). It separates the two effects.
ARMS = tuple(os.environ.get("BENCH_ARMS", "direct,passthrough,mahlas").split(","))
TOOLS = ["Read", "Edit", "Write", "Grep", "Glob"]
_TOKEN = re.compile(r"\w+|\W")


def clean_env() -> dict[str, str]:
    drop = ("CLAUDE_CODE", "CLAUDECODE", "ANTHROPIC", "VIRTUAL_ENV")
    return {k: v for k, v in os.environ.items() if not k.startswith(drop)}


def mahlas(cwd: Path, *args: str, timeout: int = 900) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["uv", "run", "--project", str(REPO), "mahlas", *args],
        cwd=cwd, env=clean_env(), capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=timeout,
    )


def run_claude(arm: str, cwd: Path, prompt: str, model: str, timeout: int = 900) -> dict[str, Any]:
    """One headless task. The prompt goes on stdin (a .cmd launcher mangles multi-line args)."""
    claude = os.environ["CLAUDE_BIN"]
    args = ["-p", "--model", model, "--permission-mode", "acceptEdits",
            "--allowedTools", *TOOLS, "--output-format", "json"]
    if arm == "mahlas":
        cmd = ["uv", "run", "--project", str(REPO), "mahlas", "claude", "--claude-bin", claude,
               "--mahlas-no-scan", *args]
    else:
        cmd = [claude, *args]
    env = clean_env()
    # The 2x2 that separates the two parts of the client setup: a custom base URL, and the variable.
    if arm in ("passthrough", "passthrough_noflag"):
        env["ANTHROPIC_BASE_URL"] = os.environ["PASSTHROUGH_URL"]
    if arm in ("passthrough", "direct_flag"):
        env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    start = time.time()
    try:
        r = subprocess.run(
            cmd, cwd=cwd, env=env, input=prompt, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
        )
        d = json.loads(r.stdout[r.stdout.index("{"):])
    except (subprocess.TimeoutExpired, ValueError) as e:
        return {"error": type(e).__name__, "seconds": time.time() - start}
    u = d.get("usage", {})
    return {
        "error": d.get("result") if d.get("is_error") else None,
        "result": d.get("result"),
        "seconds": time.time() - start,
        "turns": d.get("num_turns"),
        "cost": d.get("total_cost_usd"),
        "output_tokens": u.get("output_tokens"),
        "models": sorted(d.get("modelUsage", {})),
        "input_tokens": sum(u.get(k) or 0 for k in (
            "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")),
    }


def scan_args() -> list[str]:
    """``mahlas scan`` with the local model when MAHLAS_BENCH_LLM names one (empty: rules only)."""
    model = os.environ.get("MAHLAS_BENCH_LLM", "mimo-v2.6:9b-q4_K_M")
    url = os.environ.get("MAHLAS_BENCH_LLM_URL", "http://127.0.0.1:11434")
    if not model:
        return ["scan"]
    return ["scan", "--llm", "--backend", "ollama", "--model", model, "--base-url", url]


def egress_text(root: Path, text: str) -> str:
    """Exactly what the proxy would send for ``text`` in a tool result of the project ``root``."""
    old = Path.cwd()
    os.chdir(root)
    try:
        pipe = build_pipeline(root, Config.load(root / "mahlas.toml"))
        body = {"model": "m", "max_tokens": 1,
                "messages": [{"role": "user", "content": [{"type": "text", "text": text}]}]}
        ctx = pipe.prepare("messages", json.dumps(body).encode())
        out: str = json.loads(ctx.egress)["messages"][0]["content"][0]["text"]
        return out
    finally:
        os.chdir(old)


def hidden_stats(original: str, sent: str) -> dict[str, int]:
    """Characters and lines of ``original`` that are not in clear text in ``sent``.
    mahlas never adds or removes newlines (invariant I1), so lines pair up."""
    chars = hidden = lines = touched = 0
    for a, b in zip(original.split("\n"), sent.split("\n"), strict=True):
        x, y = _TOKEN.findall(a), _TOKEN.findall(b)
        sm = difflib.SequenceMatcher(a=x, b=y, autojunk=False)
        h = sum(len("".join(x[i1:i2])) for op, i1, i2, _, _ in sm.get_opcodes() if op != "equal")
        chars += len(a)
        hidden += h
        if a.strip():
            lines += 1
            touched += bool(h)
    return {"chars": chars, "hidden_chars": hidden, "lines": lines, "touched_lines": touched}
