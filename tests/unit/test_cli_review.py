from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from mahlas.cli import app
from mahlas.vault.termsfile import TermsFile

runner = CliRunner()


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "app.py").write_text(
        "# Zorbatron integration for Quuxcorp\nclass ZorbatronClient:\n    pass  # Quuxcorp\n"
    )
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_init_scan_review_flow(project: Path) -> None:
    assert runner.invoke(app, ["init"]).exit_code == 0
    r = runner.invoke(app, ["scan"])
    assert r.exit_code == 0, r.output
    assert "Zorbatron" in r.output and "Quuxcorp" in r.output

    # Both are UNKNOWN, most frequent first: Zorbatron x2, Quuxcorp x2 (alphabetical tie).
    r = runner.invoke(app, ["review"], input="s\nr\na\n")
    assert r.exit_code == 0, r.output
    assert "app.py:1:" in r.output  # snippet with location
    tf = TermsFile.load(project / ".mahlas" / "terms.yaml")
    decided = {t.term: t.category for t in tf.sensitive}
    assert len(decided) + len(tf.safe) >= 3  # template's Globex + two decisions
    assert ("Quuxcorp" in decided and "Zorbatron" in tf.safe) or (
        "Zorbatron" in decided and "Quuxcorp" in tf.safe
    )

    r = runner.invoke(app, ["review", "--list"])
    assert "nothing to review" in r.output


def test_review_flags(project: Path) -> None:
    runner.invoke(app, ["scan"])
    r = runner.invoke(
        app, ["review", "--sensitive", "Quuxcorp", "--category", "org", "--safe", "Zorbatron"]
    )
    assert r.exit_code == 0, r.output
    tf = TermsFile.load(project / ".mahlas" / "terms.yaml")
    assert [(t.term, t.category) for t in tf.sensitive] == [("Quuxcorp", "org")]
    assert tf.safe == ["Zorbatron"]
    # Flipping a decision replaces it.
    runner.invoke(app, ["review", "--safe", "quuxcorp"])
    tf = TermsFile.load(project / ".mahlas" / "terms.yaml")
    assert tf.sensitive == [] and set(tf.safe) == {"Zorbatron", "quuxcorp"}
