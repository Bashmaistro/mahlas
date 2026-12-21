"""Ollama from the window: find it, start it, list, size, pull and delete models (§10.6).

Nothing here installs Ollama: the window only links to the official download page. A model is
pulled only after the window has shown its size and the free disk space.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from mahlas.ui.settings import OLLAMA_URL

REGISTRY = "https://registry.ollama.ai"
# Suggestions only. mahlas has been measured with the first one; the others are smaller and
# untested, for machines without enough memory.
SUGGESTED: list[dict[str, Any]] = [
    {
        "name": "mimo-v2.6:9b-q4_K_M",
        "note": "mahlas bununla ölçüldü. 8 GB ekran kartı belleği önerilir.",
        "tested": True,
    },
    {
        "name": "qwen2.5:7b-instruct",
        "note": "Daha yaygın bir model. mahlas ile ölçülmedi.",
        "tested": False,
    },
    {
        "name": "qwen2.5:3b-instruct",
        "note": "Zayıf bilgisayarlar için. mahlas ile ölçülmedi, daha çok hata beklenir.",
        "tested": False,
    },
]


def download_page() -> str:
    os_name = {"win32": "windows", "darwin": "mac"}.get(sys.platform, "linux")
    return f"https://ollama.com/download/{os_name}"


def find_binary() -> str | None:
    found = shutil.which("ollama")
    if found:
        return found
    candidates = []
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        if local:
            candidates.append(Path(local) / "Programs" / "Ollama" / "ollama.exe")
    elif sys.platform == "darwin":
        candidates += [
            Path("/Applications/Ollama.app/Contents/Resources/ollama"),
            Path("/usr/local/bin/ollama"),
            Path("/opt/homebrew/bin/ollama"),
        ]
    else:
        candidates += [Path("/usr/local/bin/ollama"), Path("/usr/bin/ollama")]
    return next((str(p) for p in candidates if p.is_file()), None)


def version(url: str = OLLAMA_URL) -> str | None:
    """The version of the server at ``url``, or None if nothing answers."""
    try:
        r = httpx.get(f"{url}/api/version", timeout=2.0)
        r.raise_for_status()
        v = r.json().get("version")
        return str(v) if v else "?"
    except (httpx.HTTPError, ValueError, AttributeError):
        return None


class Server:
    """``ollama serve`` started by the window; stopped with it, and only that one."""

    def __init__(self) -> None:
        self.proc: subprocess.Popen[bytes] | None = None

    def start(self, binary: str, url: str = OLLAMA_URL, wait_s: float = 20.0) -> bool:
        if version(url) is not None:
            return True
        env = dict(os.environ)
        env.setdefault("OLLAMA_HOST", url.split("://", 1)[-1])
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.proc = subprocess.Popen(
            [binary, "serve"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=flags,
        )  # fmt: skip
        end = time.time() + wait_s
        while time.time() < end:
            if version(url) is not None:
                return True
            if self.proc.poll() is not None:
                return False
            time.sleep(0.3)
        return False

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
        self.proc = None


def installed(url: str = OLLAMA_URL) -> list[dict[str, Any]]:
    r = httpx.get(f"{url}/api/tags", timeout=5.0)
    r.raise_for_status()
    out = []
    for m in r.json().get("models", []):
        d = m.get("details") or {}
        out.append({
            "name": m.get("name") or m.get("model"),
            "size": int(m.get("size") or 0),
            "params": d.get("parameter_size", ""),
            "quant": d.get("quantization_level", ""),
        })  # fmt: skip
    return sorted(out, key=lambda m: str(m["name"]))


def split_name(name: str) -> tuple[str, str]:
    """``qwen2.5:7b`` -> ("library/qwen2.5", "7b"); ``user/model`` keeps its namespace."""
    model, _, tag = name.strip().partition(":")
    repo = model if "/" in model else f"library/{model}"
    return repo, tag or "latest"


def remote_size(name: str, client: httpx.Client | None = None) -> int | None:
    """Download size in bytes, from the registry's manifest. None if it cannot be found."""
    repo, tag = split_name(name)
    own = client is None
    c = client or httpx.Client(timeout=10.0)
    try:
        r = c.get(
            f"{REGISTRY}/v2/{repo}/manifests/{tag}",
            headers={"Accept": "application/vnd.docker.distribution.manifest.v2+json"},
        )
        if r.status_code != 200:
            return None
        m = r.json()
        parts = [*m.get("layers", []), m.get("config") or {}]
        return sum(int(p.get("size") or 0) for p in parts) or None
    except (httpx.HTTPError, ValueError):
        return None
    finally:
        if own:
            c.close()


def models_dir() -> Path:
    own = os.environ.get("OLLAMA_MODELS")
    return Path(own) if own else Path.home() / ".ollama" / "models"


def free_bytes(path: Path | None = None) -> int:
    p = path or models_dir()
    while not p.exists() and p != p.parent:
        p = p.parent
    return shutil.disk_usage(p).free


def pull(
    name: str,
    on_progress: Callable[[float | None, str], None],
    *,
    url: str = OLLAMA_URL,
    cancelled: Callable[[], bool] = lambda: False,
) -> bool:
    """Pulls ``name``. Returns True when done, False when cancelled. Raises on an error."""
    done: dict[str, tuple[int, int]] = {}
    with httpx.stream(
        "POST", f"{url}/api/pull", json={"model": name, "name": name, "stream": True}, timeout=None
    ) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if cancelled():
                return False
            if not line.strip():
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("error"):
                raise RuntimeError(str(ev["error"]))
            if ev.get("digest") and ev.get("total"):
                done[ev["digest"]] = (int(ev.get("completed") or 0), int(ev["total"]))
            total = sum(t for _, t in done.values())
            got = sum(c for c, _ in done.values())
            on_progress(got / total if total else None, str(ev.get("status", "")))
            if ev.get("status") == "success":
                return True
    return True


def delete(name: str, url: str = OLLAMA_URL) -> None:
    r = httpx.request(
        "DELETE", f"{url}/api/delete", json={"model": name, "name": name}, timeout=30.0
    )
    r.raise_for_status()
