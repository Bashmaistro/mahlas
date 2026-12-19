"""The window's logic without any GUI: how ``claude`` is started and how its output is read.

``claude -p --output-format stream-json`` prints one JSON object per line. We turn those
into a few display items. Nothing here touches the network or the proxy.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Literal

Mode = Literal["direct", "passthrough", "mahlas"]
MODES: tuple[Mode, ...] = ("direct", "passthrough", "mahlas")
READ_ONLY_TOOLS = ("Read", "Grep", "Glob")
WRITE_TOOLS = ("Bash", "PowerShell", "Edit", "Write", "NotebookEdit")
STRIP_PREFIXES = ("CLAUDE_CODE", "CLAUDECODE", "ANTHROPIC", "VIRTUAL_ENV")


@dataclass(frozen=True)
class Item:
    """``kind``: init | text | tool | result | error."""

    kind: str
    text: str = ""
    session_id: str = ""
    cost: float = 0.0


def build_command(
    claude: str,
    *,
    model: str = "sonnet",
    resume: str | None = None,
    allow_edits: bool = False,
    shell: bool = True,
) -> list[str]:
    cmd = [claude, "-p", "--output-format", "stream-json", "--verbose", "--model", model]
    if allow_edits:
        cmd += ["--permission-mode", "acceptEdits"]
        if not shell:  # a shadow workspace: a command could reach the real files
            cmd += ["--disallowedTools", "Bash", "PowerShell"]
    else:
        cmd += ["--allowedTools", *READ_ONLY_TOOLS, "--disallowedTools", *WRITE_TOOLS]
    if resume:
        cmd += ["--resume", resume]
    return cmd


def child_env(base: dict[str, str], base_url: str | None) -> dict[str, str]:
    """A clean environment: no variables of an enclosing Claude Code session, and the base
    URL only when a proxy is in use."""
    env = {k: v for k, v in base.items() if not k.startswith(STRIP_PREFIXES)}
    if base_url:
        env["ANTHROPIC_BASE_URL"] = base_url
        env.setdefault("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1")
    return env


def _summary(args: object) -> str:
    if isinstance(args, dict):
        for key in ("file_path", "path", "pattern", "command", "url"):
            v = args.get(key)
            if isinstance(v, str):
                return v if len(v) <= 70 else v[:67] + "..."
    return ""


def parse_line(line: str) -> list[Item]:
    try:
        d = json.loads(line)
    except ValueError:
        return []
    if not isinstance(d, dict):
        return []
    kind = d.get("type")
    if kind == "system" and d.get("subtype") == "init":
        return [Item("init", session_id=str(d.get("session_id", "")))]
    if kind == "assistant":
        content = (d.get("message") or {}).get("content")
        out: list[Item] = []
        for b in content if isinstance(content, list) else []:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "text" and isinstance(b.get("text"), str) and b["text"].strip():
                out.append(Item("text", b["text"]))
            elif b.get("type") == "tool_use":
                out.append(Item("tool", f"{b.get('name', '?')}({_summary(b.get('input'))})"))
        return out
    if kind == "result":
        failed = bool(d.get("is_error")) or d.get("subtype") != "success"
        text = str(d.get("result") or d.get("subtype") or "")
        cost = d.get("total_cost_usd")
        return [
            Item(
                "error" if failed else "result",
                text,
                str(d.get("session_id", "")),
                float(cost) if isinstance(cost, int | float) else 0.0,
            )
        ]
    return []


def default_env() -> dict[str, str]:
    return dict(os.environ)
