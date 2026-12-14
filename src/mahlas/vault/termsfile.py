"""``.mahlas/terms.yaml``: the human-reviewed, committable policy (ARCHITECTURE §7)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, field_validator

from mahlas.core.transform import Transformer

Category = Literal[
    "org", "person", "product", "codename", "domain", "location", "generic", "public_lib", "other"
]

# Labels never treated as sensitive when a domain term is split.
PUBLIC_SUFFIX_LABELS = frozenset(
    [
        "com",
        "net",
        "org",
        "io",
        "co",
        "uk",
        "de",
        "fr",
        "nl",
        "eu",
        "us",
        "tr",
        "gov",
        "edu",
        "biz",
        "info",
        "dev",
        "app",
        "cloud",
        "local",
        "internal",
        "corp",
        "lan",
        "intranet",
        "localhost",
    ]
)


class SensitiveTerm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    term: str
    category: Category = "other"
    match: Literal["substring", "boundary"] | None = None


class Pattern(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    regex: str
    kind: Literal["secret"] = "secret"

    @field_validator("regex")
    @classmethod
    def _compiles(cls, v: str) -> str:
        re.compile(v)
        return v


class TermsFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sensitive: list[SensitiveTerm] = []
    safe: list[str] = []
    patterns: list[Pattern] = []

    @classmethod
    def load(cls, path: Path) -> TermsFile:
        if not path.exists():
            return cls()
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return cls.model_validate(data)

    def save(self, path: Path) -> None:
        data: dict[str, object] = {
            "sensitive": [
                {k: v for k, v in t.model_dump().items() if v is not None} for t in self.sensitive
            ],
            "safe": list(self.safe),
            "patterns": [p.model_dump() for p in self.patterns],
        }
        header = (
            "# mahlas policy: commit this file so the team shares it. `mahlas review` edits it.\n"
        )
        body = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
        path.write_text(header + body, encoding="utf-8")

    def decide(self, term: str, decision: str, category: Category = "other") -> None:
        """Record a user decision, replacing any earlier one for the same term."""
        from mahlas.core.casing import fold

        norm = fold(term)
        self.sensitive = [t for t in self.sensitive if fold(t.term) != norm]
        self.safe = [t for t in self.safe if fold(t) != norm]
        if decision == "sensitive":
            self.sensitive.append(SensitiveTerm(term=term, category=category))
        else:
            self.safe.append(term)

    def expanded(self) -> list[SensitiveTerm]:
        """Domain terms like ``globex.com.tr`` become their non-public labels."""
        out: list[SensitiveTerm] = []
        for t in self.sensitive:
            if t.category == "domain" and "." in t.term:
                for label in t.term.split("."):
                    if label and label.lower() not in PUBLIC_SUFFIX_LABELS:
                        out.append(SensitiveTerm(term=label, category="domain", match=t.match))
            else:
                out.append(t)
        return out

    def apply(self, t: Transformer) -> None:
        for s in self.safe:
            t.add_safe(s, override=True)
        for term in sorted(self.expanded(), key=lambda x: x.term):
            t.add_term(term.term, term.category, term.match, source="user")
        t.extra_secret_patterns = [re.compile(p.regex) for p in self.patterns]
