"""LLM refinement of scan results (ARCHITECTURE §8 step 6, §9.2).

T1 classifies UNKNOWN terms with their contexts. T2 reads free text (commit
messages, docs) for names the rules cannot see. Verdicts below the confidence
threshold leave a term UNKNOWN: pseudonymized in strict mode (fail-closed).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from mahlas.core.casing import fold
from mahlas.core.split import subwords
from mahlas.discovery.gitmeta import _git
from mahlas.discovery.names import only_words
from mahlas.discovery.scanner import Decision, Scanner, ScanReport
from mahlas.discovery.suspects import SUSPECT, drop_public, find_suspects
from mahlas.llm.backend import LLMBackend
from mahlas.llm.classifier import Classifier, TermInput

DOC_SUFFIXES = (".md", ".rst", ".txt", ".adoc")
MAX_FREE_TEXTS = 400
_PARA = re.compile(r"\n\s*\n")

MIN_ID_DIGITS = 6


@dataclass
class LLMPassReport:
    classified: int = 0
    cached: int = 0
    to_sensitive: int = 0
    to_safe: int = 0
    ner_terms: int = 0
    failed_batches: int = 0
    suspects: int = 0
    name_words: int = 0


def free_texts(root: Path, paths: list[str], limit: int = MAX_FREE_TEXTS) -> list[str]:
    texts: list[str] = []
    log = _git(root, "log", "-n300", "--format=%B%x00") or ""
    texts += [m.strip() for m in log.split("\x00") if m.strip()]
    for rel in paths:
        if rel.lower().endswith(DOC_SUFFIXES) and len(texts) < limit:
            try:
                text = (root / rel).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            texts += [p.strip() for p in _PARA.split(text) if 20 <= len(p.strip()) <= 1000]
    return texts[:limit]


async def hide_suspects(
    scanner: Scanner, report: ScanReport, backend: LLMBackend | None = None
) -> int:
    """Compound names that look like products: hidden until the user says otherwise."""
    user = {fold(x) for x in scanner.user.safe} | {fold(x.term) for x in scanner.user.sensitive}
    public = [v for k, v in scanner.vault.hints() if k == "dep"]
    found = [(w, n) for w, n in find_suspects(scanner.texts(report.paths), public)]
    names = [w for w, _ in found if fold(w) not in user]
    if backend is not None:
        names = await drop_public(backend, names)
    counts = dict(found)
    have = {d.norm for d in report.decisions if d.decision == "sensitive"}
    new = [
        Decision(fold(w), w, "sensitive", "other", SUSPECT, counts[w])
        for w in names
        if fold(w) not in have
    ]
    report.decisions = [d for d in report.decisions if d.norm not in {x.norm for x in new}] + new
    return len(new)


async def refine(
    scanner: Scanner,
    report: ScanReport,
    classifier: Classifier,
    *,
    threshold: float,
    doc_paths: list[str],
) -> LLMPassReport:
    vault = scanner.vault
    model = f"{classifier.backend.name}:{classifier.backend.model}"
    out = LLMPassReport()
    cache = vault.llm_verdicts(model)
    unknown = [d for d in report.decisions if d.decision == "unknown"]
    weak = [d for d in report.decisions if d.source == "vocab-weak"]
    todo = [d for d in unknown + weak if d.norm not in cache]
    out.cached = len(unknown) + len(weak) - len(todo)
    items = [TermInput(d.surface, [snip for _, _, snip in vault.contexts(d.norm)]) for d in todo]
    verdicts = await classifier.classify_terms(items)
    vault.put_llm_verdicts(
        model, [(n, v.sensitive, v.category, v.confidence) for n, v in verdicts.items()]
    )
    out.classified = len(verdicts)
    cache.update({n: (v.sensitive, v.category, v.confidence) for n, v in verdicts.items()})

    for d in weak:  # upgrade-only: a model can make a weak word SENSITIVE, nothing else
        hit = cache.get(d.norm)
        if hit is not None and hit[0] and hit[2] >= threshold:
            d.decision, d.category, d.source = "sensitive", hit[1], "llm"
            out.to_sensitive += 1

    # Names that the project only uses as ordinary words ("deniz", "rose").
    named = {d.norm: d for d in report.decisions if d.source == "gazetteer"}
    if named:
        words = await only_words(
            classifier.backend, scanner.texts(report.paths), set(named), scanner.vocab.is_name
        )
        for norm in words:
            named[norm].decision, named[norm].category, named[norm].source = (
                "safe",
                "generic",
                "llm",
            )
        out.name_words = len(words)

    by_norm = {d.norm: d for d in report.decisions}
    for d in unknown:
        hit = cache.get(d.norm)
        if hit is None or hit[2] < threshold:
            continue
        sensitive, category, _ = hit
        d.decision = "sensitive" if sensitive else "safe"
        d.category = category if sensitive else "generic"
        d.source = "llm"
        if sensitive:
            out.to_sensitive += 1
        else:
            out.to_safe += 1

    # T2: names in free text that the rules missed.
    texts = free_texts(scanner.root, doc_paths)
    for ent in await classifier.extract_entities(texts) if texts else []:
        if ent.confidence < threshold:
            continue
        for sub in subwords(ent.text):
            norm = fold(sub)
            if len(norm) < scanner.min_term_len or scanner.vocab.is_ordinary(norm):
                continue
            if norm.isdigit() and len(norm) < MIN_ID_DIGITS:
                continue  # 100 is a number in the code, not a name
            current = by_norm.get(norm)
            if current is not None and current.source in ("user", "manifest", "git"):
                continue
            if current is None:
                current = Decision(norm, sub, "sensitive", ent.category, "llm-ner", 0)
                by_norm[norm] = current
                report.decisions.append(current)
            else:
                current.decision, current.category, current.source = (
                    "sensitive",
                    ent.category,
                    "llm-ner",
                )
            out.ner_terms += 1

    out.suspects = await hide_suspects(scanner, report, classifier.backend)
    out.failed_batches = classifier.stats.failed_batches
    vault.set_terms(
        [(d.norm, d.surface, d.decision, d.category, d.source, d.count) for d in report.decisions]
    )
    return out
