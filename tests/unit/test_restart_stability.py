"""History must go out byte-identical after mahlas restarts (prefix checks on thinking blocks).

Models with preserved thinking fingerprint system, tools and every earlier message in each
thinking block's signature; a later change to them is a 400 on Opus 5.6 / Sonnet 5.6 /
Fable 5.2. `mahlas claude` starts a new proxy on every run, so `claude --resume` resends
history through a fresh engine.
"""

from __future__ import annotations

from pathlib import Path

from mahlas.config import Config
from mahlas.engine import build_transformer


def _project(
    tmp_path: Path, terms: str = "sensitive:\n  - {term: Globex, category: org}\n"
) -> Path:
    (tmp_path / ".mahlas").mkdir(exist_ok=True)
    (tmp_path / ".mahlas" / "terms.yaml").write_text(terms)
    return tmp_path


def test_words_claude_wrote_stay_readable_after_a_restart(tmp_path: Path) -> None:
    root = _project(tmp_path)
    t1, v1 = build_transformer(root, Config())
    reply = f"I added a Frobnicator helper to {t1.forward('GlobexClient')}."
    local = t1.reverse(reply)  # learns "Frobnicator" as SAFE: upstream wrote it
    egress1 = t1.forward(local)
    v1.flush(t1)
    v1.close()

    t2, v2 = build_transformer(root, Config())
    assert t2.forward(local) == egress1  # same bytes: thinking after it stays valid
    v2.close()


def test_user_terms_still_win_over_learned_words(tmp_path: Path) -> None:
    root = _project(tmp_path)
    t1, v1 = build_transformer(root, Config())
    t1.reverse("Use the Frobnicator now.")
    v1.flush(t1)
    v1.close()
    # The owner decides the word is sensitive after all.
    _project(
        root,
        "sensitive:\n  - {term: Globex, category: org}\n  - {term: Frobnicator, category: product}\n",
    )
    t2, v2 = build_transformer(root, Config())
    assert "Frobnicator" not in t2.forward("the Frobnicator helper")
    assert t2.leaks("the Frobnicator helper") != []
    v2.close()


def test_learned_words_hold_no_secret(tmp_path: Path) -> None:
    root = _project(tmp_path)
    t1, v1 = build_transformer(root, Config())
    t1.forward('password = "Zq9fakeSecretWord"')
    t1.reverse(f"Keep {t1.forward('password = "Zq9fakeSecretWord"')} as is.")
    v1.flush(t1)
    v1.close()
    raw = b"".join(p.read_bytes() for p in (root / ".mahlas").glob("vault.db*"))
    assert b"Zq9fakeSecretWord" not in raw  # I8
