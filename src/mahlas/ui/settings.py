"""The window's own settings: the chosen local model and the claude program (ARCHITECTURE §10.6).

One small JSON file per user, in the usual place of each OS. A project's ``mahlas.toml`` wins.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

OLLAMA_URL = "http://127.0.0.1:11434"


def folder() -> Path:
    own = os.environ.get("MAHLAS_SETTINGS_DIR")
    if own:
        return Path(own)
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "mahlas"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "mahlas"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "mahlas"


def load() -> dict[str, Any]:
    try:
        data = json.loads((folder() / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save(**changes: Any) -> dict[str, Any]:
    data = load() | {k: v for k, v in changes.items() if v is not None}
    d = folder()
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / "settings.json.tmp"
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(d / "settings.json")
    return data
