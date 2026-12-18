"""The local model writes the task Claude gets, from the conversation so far (ARCHITECTURE §10.5).

Claude Code stays stateless: the conversation lives here, on this machine. The brief resolves
references ("do the same for the other one"), carries only the context the task needs, and keeps
every explicit requirement. It runs before the request path, and whatever it writes still goes
through the proxy like any other text.

A small model can distort a task, and Claude never sees the user's own words, so the brief is
checked: every number, quoted text, file name and identifier in the user's message must be in it.
If not, the user's words are sent and the brief only rides along as a context note.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from mahlas.llm.backend import LLMBackend

MAX_TURNS = 6
ANSWER_CHARS = 600
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"task": {"type": "string"}},
    "required": ["task"],
}
SYSTEM = (
    "You rewrite a user's latest message to a coding assistant into one self-contained task, "
    "using the earlier conversation only where the message depends on it (words like 'it', "
    "'that function', 'the same'). Rules: write in the language of the user's message; keep every "
    "requirement, number, name, file name and quoted text exactly as written; add nothing the "
    "user did not ask for; mention earlier work only if the task needs it; no greeting, no "
    "explanation. Answer with the task text only."
)
KEEP = re.compile(
    r"`([^`\n]+)`"  # `code`
    r'|"([^"\n]+)"'  # "quoted"
    r"|(\b\d+(?:[.,]\d+)?)"  # numbers
    r"|([\w./\\-]+\.\w{1,5}\b)"  # file names
    r"|(\b[A-Za-z]+_[A-Za-z0-9_]+\b)"  # snake_case
    r"|(\b[A-Z][a-z]+[A-Z]\w*\b)"  # CamelCase
)


@dataclass
class Turn:
    user: str
    answer: str = ""
    applied: list[str] = field(default_factory=list)


def must_keep(original: str) -> list[str]:
    return [next(g for g in m.groups() if g) for m in KEEP.finditer(original)]


def preserved(original: str, brief: str) -> bool:
    low = brief.lower()
    return all(tok.lower() in low for tok in must_keep(original))


def compose(original: str, brief: str) -> str:
    if len(brief.strip()) < 8 or len(brief) > 6000:
        return original
    if preserved(original, brief):
        return brief.strip()
    return f"{original}\n\n(Context note from earlier in the conversation: {brief.strip()})"


def _history(turns: list[Turn]) -> str:
    out = []
    for i, t in enumerate(turns[-MAX_TURNS:], 1):
        line = f"{i}. User: {t.user}\n   Assistant: {t.answer[:ANSWER_CHARS]}"
        if t.applied:
            line += f"\n   Files changed: {', '.join(t.applied)}"
        out.append(line)
    return "\n".join(out)


async def write_brief(backend: LLMBackend, turns: list[Turn], message: str) -> str:
    """The task to send. Falls back to the user's own words (first message, model failure)."""
    if not turns:
        return message
    user = f"Earlier conversation:\n{_history(turns)}\n\nLatest message:\n{message}"
    try:
        raw = await backend.complete_json(
            [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
            SCHEMA,
            max_tokens=700,
        )
    except Exception:
        return message
    brief = raw.get("task") if isinstance(raw, dict) else None
    return compose(message, brief) if isinstance(brief, str) else message
