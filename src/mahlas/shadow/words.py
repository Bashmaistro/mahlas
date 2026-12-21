"""The words of the user's message that the project does not know (ARCHITECTURE §10.5).

Strict mode hides every word nobody has judged. The scan judges the project's own words, but a
task is new text: "ardışık" or "etkilenmesin" may occur nowhere in the code, and Claude would get
a made-up word in their place. So, before anything is sent, the local model judges them with the
classifier of the scan. It is good at words but lets through names that have a meaning
("havuzbaşı"), so the model is also asked which words of the message name somebody or something;
those stay hidden. No model, no answer or a doubtful one: the word stays hidden.

The other way round, a word of the dictionary can be a codename ("turna projesi"). The names the
model finds include generic words ("projesi", "customer"), so each one is checked twice: is the
word itself about software or business, and is it a name in this message. What remains is hidden.

Person names that are also words ("nehir", "green") pass only if two questions about this message
both say that it is the ordinary word: the one of the scan (``discovery/names.py``) and the last
one above.
"""

from __future__ import annotations

import random
from pathlib import Path
from typing import Any

from mahlas.config import Config
from mahlas.core.casing import fold
from mahlas.core.split import subwords
from mahlas.core.transform import Transformer
from mahlas.discovery.names import lines_with, never_a_person
from mahlas.discovery.vocabulary import ascii_fold, get_vocabulary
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

FIELD = (
    "You get one Turkish or English word, maybe with suffixes. Which field does it belong to?\n"
    "work: words people use about software, computers, offices, trade, documents or tasks: "
    "project, team, customer, server, page, module, report, button, payment, release, table, "
    "core, search, update; proje, ekip, müşteri, sunucu, sayfa, sürüm, fatura, ayar.\n"
    "other: animals, plants, weather, sky, food, stones, places, family names, first names, "
    "history, myths, feelings, nature: eagle, oak, storm, river, saffron; kartal, çınar, "
    "fırtına, ırmak, tepe."
)
KIND = (
    "You get a message to a programmer and one word from it. Say what the word refers to in this "
    "message (a few English words), then its kind.\n"
    "name: what somebody or something is called: one particular person, company, customer, team, "
    "project, product, version, server, place or branch. Often an ordinary word is used as such "
    "a name.\n"
    "word: its normal meaning, a kind of thing, an action, a feature, a role, or well-known "
    "public software.\n"
    "Examples: 'kartal projesi yavaş' kartal: the project called kartal, name; projesi: a "
    "project, word. 'kartal simgesini büyüt' kartal: the bird, word. 'maple branch is broken' "
    "maple: the branch called maple, name; branch: a git branch, word. 'ask winter' winter: "
    "somebody called winter, name. 'çınar sürümü çıktı' çınar: the version called çınar, name. "
    "'müşteri servisi yavaş' müşteri: customers, word; servisi: a service, word. 'sayfa modülü' "
    "sayfa: pages, word. 'React sayfası' React: public software, word."
)


async def _choice(
    backend: LLMBackend, system: str, user: str, key: str, options: list[str], *, why: str = ""
) -> str:
    """One of ``options``, or "" without a valid answer. ``why`` is a field written first."""
    fields: dict[str, Any] = {why: {"type": "string", "maxLength": 50}} if why else {}
    fields[key] = {"type": "string", "enum": options}
    try:
        raw = await backend.complete_json(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            {"type": "object", "properties": fields, "required": list(fields)},
            max_tokens=60,
        )
    except Exception:
        return ""
    got = raw.get(key) if isinstance(raw, dict) else None
    return got if got in options else ""


async def _kind(backend: LLMBackend, message: str, word: str) -> str:
    user = f"Message: {message}\nWord: {word}"
    return await _choice(backend, KIND, user, "kind", ["name", "word"], why="refers_to")


async def _is_codename(backend: LLMBackend, message: str, word: str) -> bool:
    """For a word the model listed as a name. Only a clear answer clears it."""
    if await _choice(backend, FIELD, word, "field", ["work", "other"]) == "work":
        return False
    user = f"Message: {message}\nWord: {word}"
    return await _choice(backend, KIND, user, "kind", ["name", "word"], why="refers_to") != "word"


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


async def settle_words(
    backend: LLMBackend, t: Transformer, root: Path, text: str, cfg: Config
) -> list[str]:
    """Decides about the words of ``text`` that the project does not know: ordinary ones pass,
    dictionary words used as a name are hidden. Returns the latter. Must run before ``text`` or
    anything built from it is transformed: a word that has an alias keeps it."""
    if not t.strict:
        return []
    vocab = get_vocabulary(cfg.vocab.en_zipf, cfg.vocab.tr_zipf)
    message = t.mask_secrets(text)
    try:
        named: set[str] | None = await _named(backend, message)
    except Exception:  # unknown words stay hidden
        named = None
    vault = Vault(state_dir(root) / "vault.db")
    try:
        decided = {r[0] for r in vault.terms()}  # the scan read the project; it wins
        found = {
            n: x
            for n, x in t.new_unknown(text).items()
            if n not in decided and not vocab.is_name(n)
        }
        t.release(await _ordinary(backend, vault, found, named, cfg))
        hidden: list[str] = []
        words = {fold(w): w for w in reversed(subwords(message))}
        # Names that are also words ("nehir", "green"): asked for every message, because the next
        # one may mean the person. Nothing is kept for later sessions.
        people = {
            n
            for n in words
            if vocab.is_name(n) and n not in decided and n not in t.terms and n not in t.safe
        }
        lines = lines_with([("", message)], people, vocab.is_name)  # without the sure people
        plain = {
            n
            for n, x in lines.items()
            if x
            and await never_a_person(backend, n, x)
            and await _kind(backend, message, words[n]) == "word"
        }
        t.release(plain)
        for n in sorted(people - plain):
            if t.is_decided(n):  # an ordinary word in an earlier message, a person now
                t.add_term(words[n], "person", "boundary", source="llm")
        for n, w in sorted(words.items()):
            if (
                n in (named or ())
                and len(n) >= t.min_term_len
                and vocab.is_safe(n)
                and ascii_fold(n) not in vocab.keywords
                and n not in decided
                and not t.is_decided(n)
                and await _is_codename(backend, message, w)
            ):
                t.add_term(w, "codename", "boundary", source="llm")
                vault.add_decision(n, w, "sensitive", "codename", "llm")
                hidden.append(w)
    finally:
        vault.close()
    return hidden


async def _ordinary(
    backend: LLMBackend,
    vault: Vault,
    found: dict[str, tuple[str, list[str]]],
    named: set[str] | None,
    cfg: Config,
) -> list[str]:
    """The unknown words that are ordinary ones for sure."""
    key = f"{backend.name}:{backend.model}"
    verdicts = {n: (s, conf) for n, (s, _, conf) in vault.llm_verdicts(key).items()}
    todo = [TermInput(surface, ctx) for n, (surface, ctx) in found.items() if n not in verdicts]
    if todo and named is not None:
        random.Random(0).shuffle(todo)  # words of one sentence must not pull each other along
        clf = Classifier(backend, batch_size=BATCH, concurrency=cfg.llm.concurrency)
        try:
            new = await clf.classify_terms(todo)
        except Exception:  # the words stay hidden
            new = {}
        # A name is kept as a doubt, not a verdict: hidden now and in later sessions.
        rows = [
            (n, True, "other", 0.0) if n in named else (n, v.sensitive, v.category, v.confidence)
            for n, v in new.items()
        ]
        vault.put_llm_verdicts(key, rows)
        verdicts |= {n: (sens, conf) for n, sens, _, conf in rows}
    return [
        n
        for n in found
        if n in verdicts and not verdicts[n][0] and verdicts[n][1] >= cfg.llm.confidence_threshold
    ]
