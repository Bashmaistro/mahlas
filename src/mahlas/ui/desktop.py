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


def too_broad(path: Path) -> bool:
    """The home folder, a folder above it or a filesystem root: never a project. The file area
    walks the project, and in a home folder that means every protected folder (Desktop,
    Documents, Photos, other apps' data), each one a macOS permission prompt."""
    try:
        p = path.expanduser().resolve()
        home = Path.home().resolve()
    except OSError:
        return True
    return p == home or p in home.parents or p == Path(p.anchor)


def start_project() -> Path | None:
    """The project chosen last in the window, if it still exists and is a real project folder."""
    last = settings.load().get("project")
    if isinstance(last, str) and Path(last).is_dir() and not too_broad(Path(last)):
        return Path(last)
    return None


def ask_project() -> Path | None:
    """Ask for the project folder with the native macOS dialog. None if cancelled."""
    start = next((d for d in (Path.home() / "Developer", Path.home() / "Projects") if d.is_dir()),
                 Path.home())  # fmt: skip
    script = (
        'POSIX path of (choose folder with prompt "mahlas: projenin klasörünü seç" '
        f'default location POSIX file "{start}")'
    )
    while True:
        try:
            out = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
        except OSError:
            return None
        if out.returncode != 0:  # cancelled
            return None
        chosen = Path(out.stdout.strip())
        if chosen.is_dir() and not too_broad(chosen):
            return chosen
        subprocess.run(
            ["osascript", "-e",
             'display alert "Bu klasör proje olamaz" message "Ev klasörü ya da onun üstündeki bir '
             'klasör seçilemez: mahlas seçilen klasörün tamamını okur. Projenin kendi klasörünü '
             'seç."'],
            capture_output=True,
        )  # fmt: skip


def main() -> None:
    if sys.platform != "win32":
        os.environ["PATH"] = merge_path(
            login_shell_path(), os.environ.get("PATH"), os.pathsep.join(USUAL_DIRS)
        )
    from mahlas.ui.webapp import run
    from mahlas.wrapper import find_claude, project_root

    os.chdir(Path.home())  # never "/", whatever launched us
    project = start_project()
    if project is None and sys.platform == "darwin":
        project = ask_project()
    if project is None:
        return  # no project chosen: nothing to open
    settings.save(project=str(project))
    run(project_root(project), find_claude(settings.load().get("claude")))


if __name__ == "__main__":
    main()
