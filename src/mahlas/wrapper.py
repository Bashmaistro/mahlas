"""``mahlas claude``: run Claude Code through the proxy (ARCHITECTURE §10.1).

1. Find the project root (git root or cwd) and load or create ``.mahlas/``.
2. Warn if the scan is stale, and offer ``mahlas scan --changed``.
3. Start the proxy on a free loopback port. Session = this process.
4. Spawn ``claude`` with ``ANTHROPIC_BASE_URL`` pointing at it.
5. Forward stdio and signals; stop the proxy when ``claude`` exits.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from mahlas.discovery.gitmeta import _git, git_files
from mahlas.vault.store import Vault

NONESSENTIAL_ENV = "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"


def project_root(cwd: Path) -> Path:
    top = _git(cwd, "rev-parse", "--show-toplevel")
    return Path(top.strip()) if top and top.strip() else cwd


@dataclass
class Staleness:
    never_scanned: bool
    changed_files: int

    @property
    def stale(self) -> bool:
        return self.never_scanned or self.changed_files > 0


def scan_staleness(root: Path, vault: Vault, limit: int = 20_000) -> Staleness:
    """Files modified after the last scan (by mtime: cheap, no hashing)."""
    last = vault.last_scan_at()
    if last is None:
        return Staleness(True, 0)
    files = git_files(root) or []
    changed = 0
    for rel in files[:limit]:
        try:
            if (root / rel).stat().st_mtime > last:
                changed += 1
        except OSError:
            continue
    return Staleness(False, changed)


def claude_fallbacks() -> list[Path]:
    """Where Claude Code's installers put ``claude``. An app opened from Finder or the
    Dock gets a minimal PATH, so these are tried when PATH has no ``claude``."""
    home = Path.home()
    return [
        home / ".local" / "bin" / "claude",
        home / ".claude" / "local" / "claude",
        Path("/opt/homebrew/bin/claude"),
        Path("/usr/local/bin/claude"),
    ]


def find_claude(explicit: str | None = None) -> str | None:
    found = explicit or os.environ.get("MAHLAS_CLAUDE_BIN") or shutil.which("claude")
    if found:
        return found
    if os.name != "nt":
        for p in claude_fallbacks():
            if p.is_file() and os.access(p, os.X_OK):
                return str(p)
    return None


def child_env(base_url: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env["ANTHROPIC_BASE_URL"] = base_url
    env.setdefault(NONESSENTIAL_ENV, "1")
    env.update(extra or {})
    return env


def run_child(argv: list[str], env: dict[str, str]) -> int:
    """Run ``argv`` with inherited stdio. Ctrl-C reaches the child through the
    terminal; this process ignores it and forwards SIGTERM/SIGHUP."""
    proc = subprocess.Popen(argv, env=env)
    # SIGHUP does not exist on Windows.
    forwarded = tuple(getattr(signal, n) for n in ("SIGTERM", "SIGHUP") if hasattr(signal, n))
    old = {s: signal.getsignal(s) for s in (*forwarded, signal.SIGINT)}

    def forward(signum: int, _frame: object) -> None:
        proc.send_signal(signum)

    try:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        for s in forwarded:
            signal.signal(s, forward)
        return proc.wait()
    finally:
        for s, h in old.items():
            signal.signal(s, h)
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()


def scan_age(vault: Vault) -> str:
    last = vault.last_scan_at()
    if last is None:
        return "never"
    minutes = int((time.time() - last) / 60)
    return f"{minutes} min ago" if minutes < 120 else f"{minutes // 60} h ago"
