"""Everything the window does, without drawing anything (ARCHITECTURE §10.6).

The window calls these methods and shows the events they report. Each message runs its own
``claude -p`` child, so the session this program runs in is never pointed at the proxy.
"""

from __future__ import annotations

import asyncio
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mahlas.ui.session import Item, build_command, child_env, default_env, parse_line

Emit = Callable[[str, dict[str, Any]], None]
LABELS: dict[str, str] = {"mahlas": "mahlas", "direct": "Düz Claude", "passthrough": "Proxy"}


class Engine:
    """Starts the proxies the modes need, and remembers the pipeline of the last project."""

    def __init__(self, backend_factory: Callable[[Path], Any] | None = None) -> None:
        self.servers: dict[str, Any] = {}
        self.pipeline: Any = None
        self.root: Path | None = None
        self.backend_factory = backend_factory  # root -> LLMBackend; None or failing: rules only

    def stop(self) -> None:
        for s in self.servers.values():
            s.stop()
        self.servers.clear()
        self.pipeline = None

    def url(self, mode: str, root: Path, say: Callable[[str], None]) -> str | None:
        if mode == "direct":
            return None
        if self.root != root:
            self.stop()
            self.root = root
        if mode in self.servers:
            return str(self.servers[mode].url)
        from mahlas.config import Config
        from mahlas.proxy.app import create_app
        from mahlas.proxy.server import ProxyServer

        cfg = Config.load(root / "mahlas.toml")
        # Keep every request of this window session, so it can be reviewed afterwards.
        cfg = cfg.model_copy(update={"audit": cfg.audit.model_copy(update={"keep_last": 500})})
        proxy_cfg = cfg.proxy.model_copy(update={"host": "127.0.0.1"})
        pipeline = None
        background: list[Any] = []
        if mode == "mahlas":
            from mahlas.engine import build_pipeline

            self._scan_if_needed(root, cfg, say)
            pipeline = build_pipeline(root, cfg)
            self.pipeline = pipeline
            if pipeline.worker is not None:
                background.append(pipeline.worker.run)
        server = ProxyServer(create_app(proxy_cfg, pipeline=pipeline, background=background))
        server.start()
        self.servers[mode] = server
        return str(server.url)

    def _scan_if_needed(self, root: Path, cfg: Any, say: Callable[[str], None]) -> None:
        from mahlas.discovery.scanner import Scanner
        from mahlas.discovery.vocabulary import get_vocabulary
        from mahlas.engine import state_dir
        from mahlas.vault.store import Vault
        from mahlas.vault.termsfile import TermsFile

        vault = Vault(state_dir(root) / "vault.db")
        try:
            if vault.last_scan_at() is not None:
                return
            say("Proje ilk kez taranıyor. Büyük projede bu birkaç dakika sürebilir...")
            scanner = Scanner(
                root, vault, get_vocabulary(cfg.vocab.en_zipf, cfg.vocab.tr_zipf),
                min_term_len=cfg.policy.min_term_len, exclude=cfg.scan.exclude,
                user=TermsFile.load(root / ".mahlas" / "terms.yaml"),
                review_below_zipf=cfg.llm.review_below_zipf,
            )  # fmt: skip
            result = scanner.run(changed_only=False)
            self._refine(scanner, result, cfg, root, say)
        finally:
            vault.close()

    def _refine(self, scanner: Any, result: Any, cfg: Any, root: Path, say: Any) -> None:
        """The local model reviews what the rules could not decide. Without one: rules only."""
        from mahlas.discovery.llm_pass import refine
        from mahlas.llm.classifier import Classifier

        if self.backend_factory is None:
            return
        try:
            backend = self.backend_factory(root)
        except Exception:
            return
        say("Yerel model taranan kelimelere bakıyor...")
        clf = Classifier(
            backend, batch_size=cfg.llm.batch_size, concurrency=cfg.llm.concurrency,
            max_contexts=cfg.llm.max_contexts,
        )  # fmt: skip

        async def run() -> Any:
            try:
                return await refine(
                    scanner, result, clf, threshold=cfg.llm.confidence_threshold,
                    doc_paths=result.paths,
                )  # fmt: skip
            finally:
                await backend.aclose()

        asyncio.run(run())

    def sent_since(self, root: Path, since: float) -> dict[str, Any]:
        """What mahlas replaced in the requests sent since ``since``."""
        if self.pipeline is None:
            return {"requests": 0, "replacements": [], "lines": []}
        from mahlas.audit.inspect import inspect_payload

        files = [
            p
            for p in sorted((root / ".mahlas" / "audit" / "egress").glob("*.json"))
            if float(p.name.split("_")[0]) >= since
        ]
        rep: dict[tuple[str, str, str], int] = {}
        lines: list[str] = []
        for p in files:
            ins = inspect_payload(p, self.pipeline.t)
            for r in ins.replacements:
                key = (r.local, r.sent, r.kind)
                rep[key] = rep.get(key, 0) + r.count
            lines += [c.sent.strip()[:160] for c in ins.changes]
        top = sorted(rep.items(), key=lambda kv: -kv[1])[:60]
        return {
            "requests": len(files),
            "replacements": [
                {"local": a, "sent": b, "kind": k, "count": n} for (a, b, k), n in top
            ],
            "lines": list(dict.fromkeys(lines))[:12],
        }


@dataclass
class Chat:
    id: str
    title: str = "Yeni sohbet"
    mode: str = "mahlas"
    session_id: str | None = None
    shadow: Any = None  # one shadow per conversation
    turns: list[Any] = field(default_factory=list)
    pending: list[Any] | None = None  # the planned changes, until applied or dropped
    log: list[tuple[str, dict[str, Any]]] = field(default_factory=list)  # to redraw it


class Controller:
    def __init__(self, project: Path, claude: str | None, emit: Emit) -> None:
        self.project = project
        self.claude = claude
        self._emit = emit
        self.engine = Engine(self.backend)
        self.chats: dict[str, Chat] = {}
        self.chat = self.new_chat()
        self.busy = False
        self.shadow_on = True
        self.allow_edits = False
        self._prompt = ""
        self._answer = ""

    # ------------------------------------------------------------------ events

    def emit(
        self, kind: str, data: dict[str, Any] | None = None, *, chat: Chat | None = None
    ) -> None:
        c = chat or self.chat
        payload = {"chat": c.id, **(data or {})}
        if kind in ("item", "note", "user"):
            c.log.append((kind, payload))
        self._emit(kind, payload)

    def status(self, text: str) -> None:
        self.emit("status", {"text": text})

    # ------------------------------------------------------------------ chats

    def new_chat(self) -> Chat:
        c = Chat(uuid.uuid4().hex[:10])
        self.chats[c.id] = c
        self.chat = c
        return c

    def switch(self, chat_id: str) -> Chat:
        if not self.busy and chat_id in self.chats:
            self.chat = self.chats[chat_id]
        return self.chat

    def set_project(self, project: Path) -> None:
        if self.busy:
            return
        self.project = project
        self.engine.stop()
        self.chats.clear()
        self.new_chat()

    def set_mode(self, mode: str) -> None:
        """Another route is another conversation: Claude's session does not carry over."""
        if mode in LABELS and mode != self.chat.mode:
            if self.chat.turns or self.chat.session_id:
                self.new_chat()
            self.chat.mode = mode

    # ------------------------------------------------------------------ local model

    def backend(self, root: Path) -> Any:
        """The project's ``[llm]``, else the model chosen in the window. Raises if neither."""
        from mahlas.config import Config
        from mahlas.llm.backend import make_backend
        from mahlas.ui import settings

        c = Config.load(root / "mahlas.toml").llm
        if c.backend != "null" and c.model:
            return make_backend(c.backend, c.base_url, c.model, allow_remote=c.allow_remote,
                                timeout=c.timeout_s)  # fmt: skip
        import os

        s = settings.load()
        if os.environ.get("MAHLAS_UI_LLM"):  # for scripted runs
            s = {"model": os.environ["MAHLAS_UI_LLM"],
                 "base_url": os.environ.get("MAHLAS_UI_LLM_URL", settings.OLLAMA_URL)}  # fmt: skip
        if not s.get("model"):
            raise RuntimeError(
                "Yerel model seçilmedi. Soldaki Modeller bölümünden bir model seç ya da indir."
            )
        return make_backend("ollama", s.get("base_url", settings.OLLAMA_URL), s["model"],
                            allow_remote=False, timeout=c.timeout_s)  # fmt: skip

    # ------------------------------------------------------------------ one message

    def submit(self, prompt: str) -> bool:
        prompt = prompt.strip()
        if not prompt or self.busy:
            return False
        if self.claude is None:
            self.emit(
                "item",
                {"kind": "error", "text": "claude programı bulunamadı. Ayarlar'dan yolunu seç."},
            )
            return False
        chat = self.chat
        if not chat.turns and chat.title == "Yeni sohbet":
            chat.title = prompt.splitlines()[0][:48]
            self.emit("chats", {})
        chat.pending = None
        self.emit("user", {"text": prompt})
        self.busy = True
        self._prompt, self._answer = prompt, ""
        threading.Thread(target=self._work, args=(chat, prompt), daemon=True).start()
        return True

    def _work(self, chat: Chat, prompt: str) -> None:
        started = time.time()
        project = self.project
        try:
            url = self.engine.url(chat.mode, project, self.status)
            use_shadow = chat.mode == "mahlas" and self.shadow_on
            task = prompt
            shadow = None
            if use_shadow:
                shadow, task = self.prepare(chat, project, prompt)
            self.status(f"Claude çalışıyor ({LABELS[chat.mode]})...")
            if self.engine.pipeline is not None:
                self.engine.pipeline.reverse_tools = not use_shadow
            if shadow is None:
                chat.session_id, _ = self.run_claude(
                    prompt, project, url, chat.session_id, edits=self.allow_edits
                )
            else:
                self.run_in_shadow(task, project, shadow, url)
                from mahlas.shadow.workspace import plan_changes

                assert self.engine.pipeline is not None
                chat.pending = plan_changes(shadow, self.engine.pipeline.t)
                self.emit("plan", {"changes": self.plan_view(chat)})
            if chat.mode == "mahlas":
                self.emit("sent", self.engine.sent_since(project, started - 1))
            self.emit("files", {})
        except Exception as e:  # the window must survive anything
            self.emit("item", {"kind": "error", "text": f"{type(e).__name__}: {e}"})
        if chat.shadow is not None:
            from mahlas.shadow.brief import Turn

            chat.turns.append(Turn(prompt, self._answer))
        self.busy = False
        self.emit("done", {"seconds": round(time.time() - started, 1)})

    def prepare(self, chat: Chat, project: Path, prompt: str) -> tuple[Any, str]:
        """Local model, before Claude starts: judge the words of the task, pick files, keep one
        shadow for the conversation, and write the task from the conversation so far."""
        from mahlas.config import Config
        from mahlas.discovery.scanner import walk
        from mahlas.shadow.brief import drop_background, write_brief
        from mahlas.shadow.parts import parts_of
        from mahlas.shadow.select import SelectionError, select_files
        from mahlas.shadow.words import settle_words
        from mahlas.shadow.workspace import Shadow, build_shadow, neutral_dest

        cfg = Config.load(project / "mahlas.toml")
        files, _ = walk(project, cfg.scan.exclude, False)
        files = [f.replace("\\", "/") for f in files]
        probe = Shadow(project, project, {}, never=cfg.shadow.never)
        files = [f for f in files if not probe.is_never(f)]
        backend = self.backend(project)
        assert self.engine.pipeline is not None
        t = self.engine.pipeline.t
        recent = " ".join(x.user for x in chat.turns[-2:])
        ask = f"{recent}\n{prompt}".strip()

        async def run() -> tuple[Any, str]:
            try:
                # First: a word of the task that also occurs in a file must not get an alias.
                self.status("Yerel model görevdeki kelimelere bakıyor...")
                names = await settle_words(backend, t, project, prompt, cfg)
                self.status("Yerel model gerekli dosyaları seçiyor...")
                try:
                    sel = await select_files(backend, ask, project, files)
                except SelectionError:
                    if chat.shadow is None:
                        raise
                    sel = None  # a follow-up may need nothing new
                if chat.shadow is None:
                    chat.shadow = build_shadow(
                        project, t, [], neutral_dest(t),
                        never=cfg.shadow.never, hide_comments=cfg.shadow.hide_comments,
                    )  # fmt: skip
                if sel is not None:
                    show = None
                    if cfg.shadow.partial:
                        self.status("Yerel model gerekli parçaları seçiyor...")
                        have = set(chat.shadow.manifest_real())
                        new = [p for p in sel.paths if p not in have]
                        show = await parts_of(backend, ask, project, new)
                    chat.shadow.add_files(t, sel.paths, show)
                self.status("Yerel model görevi yazıyor...")
                task = await write_brief(backend, chat.turns, prompt)
                if cfg.shadow.narrow_task:
                    task, dropped = await drop_background(backend, task)
                    if dropped:
                        self.emit("note", {"title": "Claude'a gönderilmeyen cümleler",
                                           "lines": dropped})  # fmt: skip
                if task != prompt:  # the brief may have words of its own
                    names += await settle_words(backend, t, project, task, cfg)
                if names:
                    self.emit("note", {"title": "Ad sayılıp gizlendi (yanlışsa Adlar'dan kaldır)",
                                       "lines": names})  # fmt: skip
                return sel, task
            finally:
                await backend.aclose()

        _, task = asyncio.run(run())
        sh = chat.shadow
        self.emit("note", {
            "title": f"Claude'a verilen dosyalar ({len(sh.manifest)})",
            "lines": [p + self.shown(sh, p) for p in sh.manifest_real()],
        })  # fmt: skip
        if task != prompt:
            self.emit("note", {"title": "Claude'a giden görev", "lines": [task]})
        return sh, task

    def run_claude(
        self, task: str, cwd: Path, url: str | None, session: str | None, *,
        edits: bool, shell: bool = True,
    ) -> tuple[str | None, str]:  # fmt: skip
        """One headless run. Returns its session id and Claude's texts."""
        assert self.claude is not None
        proc = subprocess.Popen(
            build_command(self.claude, resume=session, allow_edits=edits, shell=shell),
            cwd=cwd, env=child_env(default_env(), url), stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
        )  # fmt: skip
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(task)
        proc.stdin.close()
        texts: list[str] = []
        for line in proc.stdout:
            for item in parse_line(line):
                session = item.session_id or session
                if item.kind == "text":
                    texts.append(item.text)
                self.show(item)
        proc.wait()
        return session, "\n".join(texts)

    def show(self, it: Item) -> None:
        if it.kind == "init":
            self.chat.session_id = it.session_id or self.chat.session_id
            return
        if it.kind == "result":
            self._answer = it.text
            self.chat.session_id = it.session_id or self.chat.session_id
            self.emit("item", {"kind": "cost", "text": f"{it.cost:.3f} $"})
            return
        self.emit("item", {"kind": it.kind, "text": it.text})

    def run_in_shadow(self, task: str, project: Path, shadow: Any, url: str | None) -> None:
        """Claude works in the shadow; files it finds missing are added and it goes on."""
        from mahlas.shadow import needs

        assert self.engine.pipeline is not None
        t = self.engine.pipeline.t
        session: str | None = None
        message = task + needs.NOTE
        for _ in range(needs.MAX_ROUNDS + 1):
            session, reply = self.run_claude(
                message, shadow.work, url, session, edits=True, shell=False
            )
            wanted = needs.take(shadow, t, reply)
            if not wanted:
                return
            self.status("Claude eksik dosya istedi, yerel model arıyor...")
            added, parts = self.add_needed(project, shadow, t, wanted)
            lines = [f"+ {p}{self.shown(shadow, p)}" for p in added]
            lines += [f"+ {p}: yeni bölüm{self.shown(shadow, p)}" for p in parts]
            self.emit("note", {"title": "Claude'un istediği dosyalar",
                               "lines": lines or ["(bulunamadı)"]})  # fmt: skip
            self.status("Claude devam ediyor...")
            message = needs.follow_up(len(added), len(parts))

    @staticmethod
    def shown(sh: Any, rel: str) -> str:
        """ "  (41 satır görünüyor, 680 satır gizli)" for a file that is shown in part."""
        seen, hidden = Controller.counts(sh, rel)
        return f"  ({seen} satır görünüyor, {hidden} satır gizli)" if hidden else ""

    @staticmethod
    def counts(sh: Any, rel: str) -> tuple[int, int]:
        meta = next(m for m in sh.manifest.values() if m["real"] == rel)
        spans = meta["spans"]
        hidden = sum(b - a for a, b in spans if b - a > 1)
        seen = sum(1 for a, b in spans if b - a == 1)
        return seen, hidden

    def add_needed(
        self, project: Path, shadow: Any, t: Any, wanted: list[str]
    ) -> tuple[list[str], list[str]]:
        """Adds what Claude asked for. Returns the new files and the files with new parts."""
        from mahlas.config import Config
        from mahlas.discovery.scanner import walk
        from mahlas.shadow.parts import parts_of, split_wants
        from mahlas.shadow.select import find_needed

        cfg = Config.load(project / "mahlas.toml")
        more, others = split_wants(wanted, shadow)
        parts = [rel for rel, n, ranges in more if shadow.reveal(t, rel, n, ranges)]
        if not others:
            return [], list(dict.fromkeys(parts))
        files, _ = walk(project, cfg.scan.exclude, False)
        names = [f.replace("\\", "/") for f in files]
        names = [f for f in names if not shadow.is_never(f)]
        have = set(shadow.manifest_real())
        backend = self.backend(project)

        async def run() -> None:
            try:
                found = await find_needed(backend, others, project, names, have)
                show = None
                if cfg.shadow.partial:
                    task = f"{self._prompt}\n" + "\n".join(others)
                    show = await parts_of(backend, task, project, found)
                shadow.add_files(t, found, show)
            finally:
                await backend.aclose()

        asyncio.run(run())
        new = [p for p in shadow.manifest_real() if p not in have]
        return new, list(dict.fromkeys(parts))

    # ------------------------------------------------------------------ changes

    def plan_view(self, chat: Chat | None = None) -> list[dict[str, Any]]:
        c = chat or self.chat
        return [
            {"kind": x.kind, "path": x.real, "reason": x.reason, "diff": x.diff[:20000]}
            for x in c.pending or []
        ]

    def apply(self, allow_delete: bool = False) -> dict[str, Any]:
        from mahlas.shadow.workspace import apply_changes

        c = self.chat
        if not c.pending or c.shadow is None or self.busy:
            return {"applied": [], "skipped": []}
        done = apply_changes(self.project, c.pending, c.shadow, allow_delete=allow_delete)
        c.shadow.rebase(c.pending, done)
        if c.turns:
            c.turns[-1].applied = list(done)
        skipped = [x.real for x in c.pending if x.real not in done]
        c.pending = None
        self.emit("note", {"title": "Uygulandı", "lines": done or ["hiçbiri"]})
        if skipped:
            self.emit("note", {"title": "Uygulanmayan", "lines": skipped})
        self.emit("files", {})
        return {"applied": done, "skipped": skipped}

    def drop(self) -> None:
        self.chat.pending = None
        self.emit(
            "note", {"title": "Değişiklikler atıldı, gerçek dosyalar olduğu gibi.", "lines": []}
        )

    def stop(self) -> None:
        self.engine.stop()
