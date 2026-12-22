"""Launching the window as a desktop app: minimal PATH, no terminal, no working folder."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from mahlas.ui import desktop, settings
from mahlas.wrapper import find_claude

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX shells and paths")


def _exe(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


@posix_only
def test_find_claude_without_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")  # what a Finder-launched app gets
    monkeypatch.delenv("MAHLAS_CLAUDE_BIN", raising=False)
    if Path("/opt/homebrew/bin/claude").exists() or Path("/usr/local/bin/claude").exists():
        pytest.skip("a system-wide claude would be found first")
    assert find_claude() is None
    exe = _exe(tmp_path / ".local" / "bin" / "claude")
    assert find_claude() == str(exe)
    assert find_claude("/explicit/claude") == "/explicit/claude"


@posix_only
def test_login_shell_path_ignores_rc_noise(tmp_path: Path) -> None:
    shell = tmp_path / "fakesh"
    shell.write_text(
        "#!/bin/sh\n"
        'echo "welcome banner"\n'
        f'printf "\\n{desktop.MARKER}/opt/x/bin:/usr/bin\\n"\n'
        'echo "late rc output"\n'
    )
    shell.chmod(0o755)
    assert desktop.login_shell_path(str(shell)) == "/opt/x/bin:/usr/bin"
    assert desktop.login_shell_path(str(tmp_path / "missing")) is None


def test_merge_path_keeps_order_and_drops_repeats() -> None:
    sep = os.pathsep
    got = desktop.merge_path(f"/a{sep}/b", None, f"/b{sep}{sep}/c", "~/x")
    assert got.split(sep) == ["/a", "/b", "/c", os.path.expanduser("~/x")]


def test_start_project_remembers_the_last_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MAHLAS_SETTINGS_DIR", str(tmp_path / "settings"))
    monkeypatch.setenv("HOME", str(tmp_path))
    assert desktop.start_project() == Path.home()
    proj = tmp_path / "proj"
    proj.mkdir()
    settings.save(project=str(proj))
    assert desktop.start_project() == proj
    settings.save(project=str(tmp_path / "deleted"))
    assert desktop.start_project() == Path.home()
