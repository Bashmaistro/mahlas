"""Secret detection (ARCHITECTURE §4.7).

A small gitleaks-style rule set plus key-name heuristics. Every detection is a
value span; the surrounding syntax (``password=``, quotes) is left alone.
Detections never span a newline, so a placeholder never removes one (I1).
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

PLACEHOLDER_RE = re.compile(r"MAHLAS_SECRET_[0-9A-F]{6}")


@dataclass(frozen=True, slots=True)
class Detection:
    start: int
    end: int
    kind: str

    def __repr__(self) -> str:  # never show the value (I8)
        return f"Detection({self.kind}@{self.start}:{self.end})"


# (name, pattern, group holding the secret value)
_TOKEN_RULES: list[tuple[str, re.Pattern[str], int]] = [
    ("anthropic", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}"), 0),
    ("openai", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{32,}"), 0),
    ("github", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})"), 0),
    ("gitlab", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}"), 0),
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), 0),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}"), 0),
    ("slack", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"), 0),
    ("stripe", re.compile(r"\b(?:sk|rk)_live_[A-Za-z0-9]{20,}"), 0),
    ("npm", re.compile(r"\bnpm_[A-Za-z0-9]{36}\b"), 0),
    (
        "jwt",
        re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{10,}"),
        0,
    ),
    ("url-password", re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s:/@]+:([^\s@/]+)@"), 1),
]

_KEY_NAME = (
    r"[A-Za-z0-9_.-]*(?:password|passwd|pwd|secret|token|api[_-]?key|apikey|"
    r"access[_-]?key|private[_-]?key|client[_-]?secret|credentials?)[A-Za-z0-9_.-]*"
)
_ASSIGN = re.compile(
    r"(?i)(?<![A-Za-z0-9])" + _KEY_NAME + r"[\"']?\s*(?::=|=>|[:=])\s*"
    r"(?:\"((?:[^\"\\\r\n]|\\.){4,})\"|'((?:[^'\\\r\n]|\\.){4,})'|([^\s\"',;)}\]]{6,}))"
)

_PEM_BEGIN = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
_PEM_END = re.compile(r"-----END [A-Z0-9 ]*PRIVATE KEY-----")
_PEM_LINE = re.compile(r"[^\r\n]+")

_REFERENCE = re.compile(
    r"^(?:\$\{.*\}|\$[A-Za-z_]\w*|<[^>]*>|\{\{.*\}\}|%\(.*\)s|process\.env\..*|os\.environ.*|"
    r"(?:true|false|null|none|undefined|string|str|bool|int)$)",
    re.IGNORECASE,
)


def _entropy(s: str) -> float:
    counts = Counter(s)
    n = len(s)
    return -sum(c / n * math.log2(c / n) for c in counts.values())


def _plausible_unquoted(value: str) -> bool:
    if not any(ch.isdigit() or not ch.isalnum() for ch in value):
        return False  # identifiers like password=password
    if re.fullmatch(r"[A-Za-z_][\w.]*\(?\)?", value):
        return False  # a.b.c, call()
    return _entropy(value) >= 2.5


def _plausible(value: str, quoted: bool) -> bool:
    if PLACEHOLDER_RE.search(value) or _REFERENCE.match(value):
        return False
    if " " in value.strip() and quoted and len(value.split()) > 3:
        return False  # prose, e.g. error messages
    return True if quoted else _plausible_unquoted(value)


def detect_secrets(text: str, extra: list[re.Pattern[str]] | None = None) -> list[Detection]:
    out: list[Detection] = []
    for name, rx, group in _TOKEN_RULES:
        for m in rx.finditer(text):
            if not PLACEHOLDER_RE.search(m.group(group)):
                out.append(Detection(m.start(group), m.end(group), name))
    for m in _ASSIGN.finditer(text):
        for g, quoted in ((1, True), (2, True), (3, False)):
            if m.group(g) is not None:
                if _plausible(m.group(g), quoted):
                    out.append(Detection(m.start(g), m.end(g), "assignment"))
                break
    for begin in _PEM_BEGIN.finditer(text):
        end = _PEM_END.search(text, begin.end())
        stop = end.start() if end else len(text)
        for line in _PEM_LINE.finditer(text, begin.end(), stop):
            if line.group().strip():
                out.append(Detection(line.start(), line.end(), "private-key"))
    for rx in extra or []:
        for m in rx.finditer(text):
            g = 1 if rx.groups else 0
            if m.group(g) and "\n" not in m.group(g):
                out.append(Detection(m.start(g), m.end(g), "custom"))
    return out
