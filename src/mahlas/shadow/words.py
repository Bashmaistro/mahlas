"""The words of the user's message that the project does not know (ARCHITECTURE §10.5).

Strict mode hides every word nobody has judged. The scan judges the project's own words, but a
task is new text: "ardışık" or "etkilenmesin" may occur nowhere in the code, and Claude would get
a made-up word in their place. So, before anything is sent, the local model judges them with the
classifier of the scan. It is good at words but lets through names that have a meaning
("havuzbaşı"), so the model is also asked which words of the message name somebody or something;
those stay hidden. No model, no answer or a doubtful one: the word stays hidden.
"""

from __future__ import annotations

import random
from pathlib import Path
from typing import Any

from mahlas.config import Config
from mahlas.core.casing import fold
from mahlas.core.split import subwords
from mahlas.core.transform import Transformer
from mahlas.discovery.vocabulary import get_vocabulary
from mahlas.engine import state_dir
from mahlas.llm.backend import LLMBackend
from mahlas.llm.classifier import Classifier, TermInput
from mahlas.vault.store import Vault

BATCH = 25
NAMES = (
    "A message to a programmer (Turkish or English, often without capital letters) goes to an "
    "outside company. List every word in it that names somebody or something in particular: a "
    "person, nickname, company, customer, partner, team, project, product, codename, version "
    "name, server, place, district or branch. A name often has an everyday meaning too: in "
    "'kartal projesine ekle' kartal is a project, in 'karşıyaka şubesi açılsın' karşıyaka is a "
    "place, in 'ask baker about it' baker is a person, in 'şimşek ekibi baksın' şimşek is a "
    "team. Copy each word exactly as written, with its suffixes. Do not list ordinary words, "
    "features, or public technologies. No names: an empty list."
)
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "names": {"type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 40}}
    },
    "required": ["names"],
}


async def _named(backend: LLMBackend, text: str) -> set[str]:
    """Words of ``text`` that the model takes for names. Raises if it does not answer."""
    raw = await backend.complete_json(
        [{"role": "system", "content": NAMES}, {"role": "user", "content": text}],
        SCHEMA,
        max_tokens=350,
    )
    if not isinstance(raw, dict) or not isinstance(raw.get("names"), list):
        raise ValueError("no list of names")
    return {fold(w) for x in raw["names"] for w in [str(x), *subwords(str(x))]}


async def release_words(
    backend: LLMBackend, t: Transformer, root: Path, text: str, cfg: Config
) -> list[str]:
    """Lets the ordinary words of ``text`` through. Returns them. Must run before ``text`` or
    anything built from it is transformed: a word that has an alias keeps it."""
    found = t.new_unknown(text)
    if not found:
        return []
    vocab = get_vocabulary(cfg.vocab.en_zipf, cfg.vocab.tr_zipf)
    key = f"{backend.name}:{backend.model}"
    vault = Vault(state_dir(root) / "vault.db")
    try:
        doubted = {r[0] for r in vault.terms()}  # the scan read the project and did not say safe
        found = {n: x for n, x in found.items() if n not in doubted and not vocab.is_name(n)}
        verdicts = {n: (s, conf) for n, (s, _, conf) in vault.llm_verdicts(key).items()}
        todo = [TermInput(surface, ctx) for n, (surface, ctx) in found.items() if n not in verdicts]
        if todo:
            random.Random(0).shuffle(todo)  # words of one sentence must not pull each other along
            clf = Classifier(backend, batch_size=BATCH, concurrency=cfg.llm.concurrency)
            try:
                named = await _named(backend, t.mask_secrets(text))
                new = await clf.classify_terms(todo)
            except Exception:  # the words stay hidden
                named, new = set(), {}
            # A name is kept as a doubt, not a verdict: hidden now and in later sessions.
            rows = [
                (n, True, "other", 0.0)
                if n in named
                else (n, v.sensitive, v.category, v.confidence)
                for n, v in new.items()
            ]
            vault.put_llm_verdicts(key, rows)
            verdicts |= {n: (sens, conf) for n, sens, _, conf in rows}
    finally:
        vault.close()
    ok = [
        n
        for n in found
        if n in verdicts and not verdicts[n][0] and verdicts[n][1] >= cfg.llm.confidence_threshold
    ]
    t.release(ok)
    return [found[n][0] for n in ok]
