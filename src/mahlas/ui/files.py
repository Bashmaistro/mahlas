"""The file area of the window: the project tree and two views of a file (ARCHITECTURE §10.6).

Paths come from the page, so every one is checked to stay inside the project. Files that exist to
hold credentials are never displayed, not even locally: a screen can be shared or recorded.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mahlas.config import Config
from mahlas.discovery.scanner import walk
from mahlas.shadow.select import CREDENTIALS
from mahlas.shadow.workspace import Shadow

MAX_SHOW = 400_000
MAX_FILES = 20_000


def inside(root: Path, rel: str) -> Path | None:
    """``root / rel`` if it is a file inside ``root`` (no ``..``, no link out), else None."""
    if not rel or "\x00" in rel or Path(rel).is_absolute():
        return None
    try:
        base = root.resolve()
        p = (base / rel).resolve()
        p.relative_to(base)
    except (OSError, ValueError):
        return None
    return p if p.is_file() else None


def is_credential(rel: str) -> bool:
    return bool(CREDENTIALS.search(rel.replace("\\", "/")))


def tree(root: Path, shadow: Shadow | None, pending: list[Any] | None) -> dict[str, Any]:
    """Every project file with what happened to it in this chat."""
    cfg = Config.load(root / "mahlas.toml")
    files, _ = walk(root, cfg.scan.exclude, False)
    probe = Shadow(root, root, {}, never=cfg.shadow.never)
    given = {}
    if shadow is not None:
        for meta in shadow.manifest.values():
            spans = meta["spans"]
            hidden = sum(b - a for a, b in spans if b - a > 1)
            given[meta["real"]] = "part" if hidden else "given"
    changed = {c.real: c.kind for c in pending or []}
    out = []
    for f in sorted(x.replace("\\", "/") for x in files)[:MAX_FILES]:
        state = "never" if is_credential(f) or probe.is_never(f) else given.get(f, "")
        out.append({"path": f, "state": state, "change": changed.get(f, "")})
    for rel, kind in changed.items():  # new files are not on disk yet
        if not any(x["path"] == rel for x in out):
            out.append({"path": rel, "state": "", "change": kind})
    return {"root": str(root), "name": root.name, "files": out, "truncated": len(files) > MAX_FILES}


def _text(p: Path) -> dict[str, Any]:
    data = p.read_bytes()
    if b"\x00" in data[:4096]:
        return {"note": "İkili dosya, gösterilmiyor."}
    text = data[:MAX_SHOW].decode("utf-8", errors="replace")
    return {"text": text, "cut": len(data) > MAX_SHOW}


def read(root: Path, rel: str, view: str, shadow: Shadow | None) -> dict[str, Any]:
    """``view``: "real" (the file on disk) or "claude" (the copy Claude was given)."""
    rel = rel.replace("\\", "/")
    cfg = Config.load(root / "mahlas.toml")
    if is_credential(rel) or Shadow(root, root, {}, never=cfg.shadow.never).is_never(rel):
        return {"note": "Gizli bilgi tutan ya da hiç verilmeyecek bir dosya; gösterilmiyor."}
    if view == "claude":
        if shadow is None:
            return {"note": "Bu sohbette Claude'a henüz dosya verilmedi."}
        key = next((k for k, m in shadow.manifest.items() if m["real"] == rel), None)
        if key is None:
            return {"note": "Claude bu dosyayı görmedi."}
        p = inside(shadow.work, key)
        if p is None:
            return {"note": "Claude bu dosyayı sildi."}
        return {**_text(p), "shadow_path": key}
    p = inside(root, rel)
    if p is None:
        return {"note": "Dosya bulunamadı."}
    return _text(p)
