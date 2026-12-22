"""The desktop window: a pywebview window around ``ui/web`` (ARCHITECTURE §10.6).

The page calls the methods of ``Api`` (pywebview's JS bridge); the controller's events are pushed
back with ``window.mahlas.on(...)``. Everything else lives in modules without a GUI.
"""

from __future__ import annotations

import json
import threading
import webbrowser
from pathlib import Path
from typing import Any

from mahlas.ui import files, ollama, settings
from mahlas.ui.controller import LABELS, Controller

WEB = Path(__file__).parent / "web"


class Api:
    """pywebview exposes every public attribute, nested ones too: only these methods are public."""

    def __init__(self, project: Path, claude: str | None) -> None:
        self._window: Any = None
        self._ctl = Controller(project, claude or settings.load().get("claude"), self._push)
        self._server = ollama.Server()
        self._pull_cancel = threading.Event()
        self._pulling = False

    # ------------------------------------------------------------------ events to the page

    def _push(self, kind: str, data: dict[str, Any]) -> None:
        if self._window is not None:
            msg = json.dumps({"kind": kind, "data": data}, ensure_ascii=False)
            self._window.evaluate_js(f"window.mahlas && window.mahlas.on({msg})")

    # ------------------------------------------------------------------ state

    def state(self) -> dict[str, Any]:
        c = self._ctl
        return {
            "project": str(c.project),
            "projectName": c.project.name,
            "claude": c.claude,
            "busy": c.busy,
            "chat": c.chat.id,
            "mode": c.chat.mode,
            "labels": LABELS,
            "shadow": c.shadow_on,
            "edits": c.allow_edits,
            "model": self._model(),
            "chats": [
                {"id": x.id, "title": x.title, "mode": x.mode} for x in reversed(c.chats.values())
            ],
        }

    def _model(self) -> str:
        try:
            b = self._ctl.backend(self._ctl.project)
        except Exception:
            return ""
        return str(b.model)

    def chat_log(self) -> list[dict[str, Any]]:
        return [{"kind": k, "data": d} for k, d in self._ctl.chat.log]

    # ------------------------------------------------------------------ chats and options

    def send(self, text: str) -> bool:
        return self._ctl.submit(text)

    def new_chat(self) -> dict[str, Any]:
        if not self._ctl.busy:
            mode = self._ctl.chat.mode
            self._ctl.new_chat().mode = mode
        return self.state()

    def switch_chat(self, chat_id: str) -> dict[str, Any]:
        self._ctl.switch(chat_id)
        return self.state()

    def set_mode(self, mode: str) -> dict[str, Any]:
        if not self._ctl.busy:
            self._ctl.set_mode(mode)
        return self.state()

    def set_option(self, name: str, value: bool) -> dict[str, Any]:
        if name == "shadow":
            self._ctl.shadow_on = bool(value)
        elif name == "edits":
            self._ctl.allow_edits = bool(value)
        return self.state()

    def pick_project(self) -> dict[str, Any]:
        import webview

        if self._ctl.busy or self._window is None:
            return self.state()
        here = str(self._ctl.project)
        got = self._window.create_file_dialog(webview.FOLDER_DIALOG, directory=here)
        if got:
            from mahlas.ui.desktop import too_broad

            chosen = Path(got[0])
            if too_broad(chosen):
                self._ctl.status(
                    "Bu klasör proje olamaz: ev klasörü ya da üstü seçilemez, çünkü mahlas "
                    "seçilen klasörün tamamını okur. Projenin kendi klasörünü seç."
                )
                return self.state()
            self._ctl.set_project(chosen)
            settings.save(project=str(self._ctl.project))  # the app reopens it next time
        return self.state()

    def pick_claude(self) -> dict[str, Any]:
        import webview

        if self._window is None:
            return self.state()
        got = self._window.create_file_dialog(webview.OPEN_DIALOG)
        if got:
            self._ctl.claude = str(got[0])
            settings.save(claude=self._ctl.claude)
        return self.state()

    # ------------------------------------------------------------------ file area

    def tree(self) -> dict[str, Any]:
        c = self._ctl.chat
        return files.tree(self._ctl.project, c.shadow, c.pending)

    def read_file(self, rel: str, view: str) -> dict[str, Any]:
        return files.read(self._ctl.project, rel, view, self._ctl.chat.shadow)

    def plan(self) -> list[dict[str, Any]]:
        return self._ctl.plan_view()

    def apply(self, allow_delete: bool = False) -> dict[str, Any]:
        return self._ctl.apply(bool(allow_delete))

    def drop(self) -> bool:
        self._ctl.drop()
        return True

    # ------------------------------------------------------------------ names

    def names(self) -> list[dict[str, Any]]:
        from mahlas.ui.names import guessed

        return [{"name": n, "count": k} for n, k in guessed(self._ctl.project)]

    def decide_names(self, hide: list[str], show: list[str]) -> dict[str, Any]:
        from mahlas.ui.names import decide

        if self._ctl.busy:
            return self.state()
        decide(self._ctl.project, [x for x in hide if len(x.strip()) >= 3], show)
        self._ctl.engine.stop()  # the next message starts with the new names
        self._ctl.new_chat()
        return self.state()

    # ------------------------------------------------------------------ local model

    def models(self) -> dict[str, Any]:
        s = settings.load()
        url = s.get("base_url", settings.OLLAMA_URL)
        binary = ollama.find_binary()
        ver = ollama.version(url)
        have: list[dict[str, Any]] = []
        if ver is not None:
            try:
                have = ollama.installed(url)
            except Exception:
                have = []
        return {
            "binary": binary,
            "running": ver is not None,
            "version": ver,
            "url": url,
            "download": ollama.download_page(),
            "installed": have,
            "suggested": ollama.SUGGESTED,
            "chosen": s.get("model", ""),
            "active": self._model(),
            "free": ollama.free_bytes(),
            "pulling": self._pulling,
        }

    def start_ollama(self) -> dict[str, Any]:
        binary = ollama.find_binary()
        if binary:
            self._server.start(binary, settings.load().get("base_url", settings.OLLAMA_URL))
        return self.models()

    def open_download(self) -> bool:
        webbrowser.open(ollama.download_page())
        return True

    def model_size(self, name: str) -> dict[str, Any]:
        return {"name": name, "size": ollama.remote_size(name), "free": ollama.free_bytes()}

    def pull(self, name: str) -> bool:
        if self._pulling or not name.strip():
            return False
        self._pulling = True
        self._pull_cancel.clear()
        url = settings.load().get("base_url", settings.OLLAMA_URL)

        def run() -> None:
            ok, err = False, ""
            try:
                ok = ollama.pull(
                    name.strip(),
                    lambda f, s: self._push("pull", {"name": name, "fraction": f, "status": s}),
                    url=url,
                    cancelled=self._pull_cancel.is_set,
                )
            except Exception as e:
                err = str(e)
            self._pulling = False
            self._push("pulled", {"name": name, "ok": ok, "error": err})

        threading.Thread(target=run, daemon=True).start()
        return True

    def cancel_pull(self) -> bool:
        self._pull_cancel.set()
        return True

    def delete_model(self, name: str) -> dict[str, Any]:
        ollama.delete(name, settings.load().get("base_url", settings.OLLAMA_URL))
        if settings.load().get("model") == name:
            settings.save(model="")
        return self.models()

    def use_model(self, name: str) -> dict[str, Any]:
        settings.save(model=name)
        return self.models()

    # ------------------------------------------------------------------ closing

    def close(self) -> None:
        self._ctl.stop()
        self._server.stop()


def run(project: Path, claude: str | None) -> None:
    import webview

    api = Api(project, claude)
    window = webview.create_window(
        "mahlas", url=str(WEB / "index.html"), js_api=api, width=1360, height=860,
        min_size=(900, 560), background_color="#262624",
    )  # fmt: skip
    if window is None:
        raise RuntimeError("pencere açılamadı")
    api._window = window
    window.events.closed += api.close
    webview.start(private_mode=True)
