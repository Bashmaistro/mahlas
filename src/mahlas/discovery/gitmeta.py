"""Identity hints from git and the OS (ARCHITECTURE §8 step 5)."""

from __future__ import annotations

import contextlib
import getpass
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

PUBLIC_GIT_HOSTS = frozenset(
    {
        "github.com",
        "gitlab.com",
        "bitbucket.org",
        "dev.azure.com",
        "ssh.dev.azure.com",
        "codeberg.org",
    }
)
_REMOTE = re.compile(r"^(?:[a-z+]+://)?(?:[^@/]+@)?([^/:]+)[:/](.+?)(?:\.git)?/?$")


@dataclass
class IdentityHints:
    persons: set[str] = field(default_factory=set)
    """Author names, email local parts, OS user."""
    orgs: set[str] = field(default_factory=set)
    """Remote owners, private git hosts."""
    own: set[str] = field(default_factory=set)
    """Repository names."""
    is_git: bool = False


def _git(root: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True, text=True, timeout=30
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout if out.returncode == 0 else None


def git_files(root: Path, changed_only: bool = False) -> list[str] | None:
    """Tracked plus untracked-but-not-ignored files, or None outside git."""
    if changed_only:
        diff = _git(root, "diff", "--name-only", "HEAD")
        untracked = _git(root, "ls-files", "--others", "--exclude-standard")
        if diff is None or untracked is None:
            return None
        return sorted({p for p in (diff + untracked).splitlines() if p})
    out = _git(root, "ls-files", "--cached", "--others", "--exclude-standard")
    return None if out is None else sorted({p for p in out.splitlines() if p})


def parse_remote(url: str) -> tuple[str, list[str]] | None:
    m = _REMOTE.match(url.strip())
    if not m:
        return None
    host, path = m.group(1).lower(), m.group(2)
    return host, [p for p in path.split("/") if p]


def identity_hints(root: Path, max_commits: int = 5000) -> IdentityHints:
    hints = IdentityHints()
    with contextlib.suppress(OSError, KeyError):
        hints.persons.add(getpass.getuser())
    hints.persons.add(Path.home().name)

    log = _git(root, "log", f"-n{max_commits}", "--format=%an%x00%ae%x00%cn%x00%ce")
    if log is None:
        return hints
    hints.is_git = True
    for line in log.splitlines():
        for i, part in enumerate(line.split("\x00")):
            if not part:
                continue
            if i % 2 == 0:
                hints.persons.add(part)
            else:
                local, _, domain = part.partition("@")
                if "noreply" in domain:
                    local = local.split("+", 1)[-1]  # 12345+login@users.noreply.github.com
                hints.persons.add(local)
    remotes = _git(root, "remote", "-v") or ""
    for line in remotes.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        parsed = parse_remote(parts[1])
        if not parsed:
            continue
        host, segments = parsed
        if host not in PUBLIC_GIT_HOSTS:
            hints.orgs.add(host)
        if segments:
            hints.own.add(segments[-1])
            hints.orgs |= set(segments[:-1])
    return hints
