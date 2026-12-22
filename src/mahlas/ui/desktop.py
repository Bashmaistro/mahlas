"""Entry point of the macOS app bundle (``Mahlas.app``), and of ``mahlas ui`` started without
a terminal (ARCHITECTURE §10.6).

An app opened from Finder, the Dock or Spotlight does not get the user's shell
environment: its PATH is ``/usr/bin:/bin:/usr/sbin:/sbin`` and its working folder is
``/``. Claude Code's own tools (git, package managers) run as children of the window and
need the real PATH, so it is read once from the login shell, as editors do.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from mahlas.ui import settings

MARKER = "__MAHLAS_PATH__"
USUAL_DIRS = ("~/.local/bin", "/opt/homebrew/bin", "/opt/homebrew/sbin", "/usr/local/bin")


def login_shell_path(shell: str | None = None, timeout: float = 5.0) -> str | None:
    """PATH as the user's interactive login shell sets it, or None if that fails."""
    sh = shell or os.environ.get("SHELL") or "/bin/zsh"
    try:
        out = subprocess.run(
            [sh, "-ilc", f'printf "\\n{MARKER}%s\\n" "$PATH"'],
            capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return None
    for line in reversed(out.stdout.splitlines()):  # rc files may print their own lines
        if line.startswith(MARKER):
            return line[len(MARKER) :] or None
    return None


def merge_path(*parts: str | None) -> str:
    """Join PATH strings in order, dropping empty and repeated entries."""
    seen: list[str] = []
    for part in parts:
        for entry in (part or "").split(os.pathsep):
            entry = os.path.expanduser(entry)
            if entry and entry not in seen:
                seen.append(entry)
    return os.pathsep.join(seen)


def start_project() -> Path:
    """The project chosen last in the window, else the home folder."""
    last = settings.load().get("project")
    if isinstance(last, str) and Path(last).is_dir():
        return Path(last)
    return Path.home()


def main() -> None:
    if sys.platform != "win32":
        os.environ["PATH"] = merge_path(
            login_shell_path(), os.environ.get("PATH"), os.pathsep.join(USUAL_DIRS)
        )
    from mahlas.ui.webapp import run
    from mahlas.wrapper import find_claude, project_root

    os.chdir(Path.home())  # never "/", whatever launched us
    run(project_root(start_project()), find_claude(settings.load().get("claude")))


if __name__ == "__main__":
    main()
