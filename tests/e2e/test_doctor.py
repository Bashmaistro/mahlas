from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from mahlas.cli import app

runner = CliRunner()


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["init"]).exit_code == 0
    (tmp_path / ".mahlas" / "terms.yaml").write_text(
        "sensitive:\n  - {term: Zorbacorp, category: org}\n  - {term: Kestrelfin, category: product}\n"
    )
    (tmp_path / "app.py").write_text("class ZorbacorpClient: pass\n")
    return tmp_path


def test_doctor_canary_passes_and_never_prints_terms(project: Path) -> None:
    r = runner.invoke(app, ["doctor", "--canary"])
    assert r.exit_code == 0, r.output
    assert r.output.count("PASS") >= 8
    assert "2 project terms checked" in r.output or "project terms checked" in r.output
    assert "Zorbacorp" not in r.output and "Kestrelfin" not in r.output


def test_doctor_canary_catches_a_broken_engine(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mahlas.proxy.anthropic import walk

    def no_transform(self: Any, body: dict[str, Any]) -> dict[str, Any]:
        return body  # a bug that forwards content untransformed

    monkeypatch.setattr(walk.RequestWalker, "walk", no_transform)
    r = runner.invoke(app, ["doctor", "--canary"])
    assert r.exit_code == 1
    assert "FAIL" in r.output


def test_doctor_flags_a_committed_vault(project: Path) -> None:
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "init", "-q"], cwd=project, check=True)
    runner.invoke(app, ["scan"])
    subprocess.run([*git, "add", "-f", ".mahlas/vault.db"], cwd=project, check=True)
    r = runner.invoke(app, ["doctor"])
    assert r.exit_code == 1
    assert "FAIL" in r.output and "vault and audit are not committed" in r.output
