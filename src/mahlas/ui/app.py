"""The desktop window (tkinter, ships with Python on Windows, macOS and Linux).

Left: a chat that looks like a terminal. Right: what mahlas changed before the text left the
machine. Each message runs a separate ``claude -p`` child, so this never points the session
you are working in at the proxy.
"""

from __future__ import annotations

import queue
import subprocess
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Any

from mahlas.ui.session import (
    Item,
    Mode,
    build_command,
    child_env,
    default_env,
    parse_line,
)

BG, PANEL, FG, MUTED = "#1b1b1a", "#222221", "#e8e6e0", "#8d8c86"
ACCENT, WARN, OK = "#0f9d8a", "#d9774f", "#5fbf8f"
MONO = ("Consolas", 11) if tk.TkVersion else ("Courier", 11)
LABELS: dict[Mode, str] = {
    "direct": "Düz Claude",
    "passthrough": "Proxy (değişiklik yok)",
    "mahlas": "mahlas",
}

# A 13x9 pixel character with a mask (a "mahlas" is a pen name). b body, m mask, e eye, p pupil.
SPRITE = [
    "..bbbbbbbbb..",
    ".bbbbbbbbbbb.",
    "bbbbbbbbbbbbb",
    "bmmmmmmmmmmmb",
    "bmmeemmmeemmb",
    "bmmmmmmmmmmmb",
    "bbbbbbbbbbbbb",
    ".bbbbbbbbbbb.",
    ".bb.bb.bb.bb.",
]
PX = 6


class Mascot(tk.Canvas):
    def __init__(self, master: tk.Misc) -> None:
        w, h = len(SPRITE[0]) * PX, (len(SPRITE) + 1) * PX
        super().__init__(master, width=w, height=h, bg=BG, highlightthickness=0)
        self.busy = False
        self._tick = 0
        self._draw()

    def _color(self, ch: str, x: int, y: int, look: int, blink: bool) -> str | None:
        if ch == ".":
            return None
        if ch == "b":
            return ACCENT
        if ch == "m":
            return "#10211f"
        if blink:  # eyes closed: draw the mask there
            return "#10211f"
        left = 3 if look < 0 else 4
        pupil = left if x < 6 else left + 5
        return "#0b0b0b" if x == pupil else "#ffffff"

    def _draw(self) -> None:
        self.delete("all")
        t = self._tick
        bob = PX // 3 if self.busy and (t // 3) % 2 else 0
        look = (-1, 0, 1, 0)[(t // 2) % 4] if self.busy else 0
        blink = (t % 40) in (0, 1) and not self.busy
        for y, row in enumerate(SPRITE):
            for x, ch in enumerate(row):
                col = self._color(ch, x, y, look, blink)
                if col:
                    self.create_rectangle(
                        x * PX, y * PX + bob, (x + 1) * PX, (y + 1) * PX + bob, fill=col, width=0
                    )

    def step(self) -> None:
        self._tick += 1
        self._draw()
        self.after(150, self.step)


class Engine:
    """Starts the proxies the three modes need, and remembers the last one built."""

    def __init__(self) -> None:
        self.servers: dict[str, Any] = {}
        self.pipeline: Any = None
        self.root: Path | None = None
        self.backend_factory: Any = None  # root -> LLMBackend; None or failing: rules only

    def stop(self) -> None:
        for s in self.servers.values():
            s.stop()
        self.servers.clear()
        self.pipeline = None

    def url(self, mode: Mode, root: Path, say: Any) -> str | None:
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
        # Keep every request's pseudonymized payload of this window session, so it can be
        # reviewed afterwards (`mahlas inspect`, or the export script).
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

    def _scan_if_needed(self, root: Path, cfg: Any, say: Any) -> None:
        from mahlas.discovery.scanner import Scanner
        from mahlas.discovery.vocabulary import get_vocabulary
        from mahlas.engine import state_dir
        from mahlas.vault.store import Vault
        from mahlas.vault.termsfile import TermsFile

        vault = Vault(state_dir(root) / "vault.db")
        try:
            if vault.last_scan_at() is not None:
                return
            say("Proje ilk kez taranıyor...")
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
        """The local model reviews the terms the rules could not decide (names that look like
        ordinary words, such as a codename). Without a model the scan stays rules-only."""
        import asyncio

        from mahlas.discovery.llm_pass import refine
        from mahlas.llm.classifier import Classifier

        try:
            backend = self.backend_factory(root) if self.backend_factory else None
        except Exception:
            backend = None
        if backend is None:
            say("Yerel model yok: tarama yalnızca kurallarla (isim kaçırabilir).")
            return
        say("Yerel model terimleri inceliyor (ilk seferde birkaç dakika sürebilir)...")
        clf = Classifier(
            backend, batch_size=cfg.llm.batch_size, concurrency=cfg.llm.concurrency,
            max_contexts=cfg.llm.max_contexts,
        )  # fmt: skip

        async def run() -> Any:
            try:
                return await refine(
                    scanner,
                    result,
                    clf,
                    threshold=cfg.llm.confidence_threshold,
                    doc_paths=result.paths,
                )
            finally:
                await backend.aclose()

        asyncio.run(run())

    def what_left(self, root: Path, since: float) -> str:
        """Plain text: what mahlas changed in requests sent since ``since``."""
        if self.pipeline is None:
            return ""
        from mahlas.audit.inspect import inspect_payload

        files = [
            p
            for p in sorted((root / ".mahlas" / "audit" / "egress").glob("*.json"))
            if float(p.name.split("_")[0]) >= since
        ]
        if not files:
            return "Bu mesajda modele giden istek kaydı bulunamadı.\n"
        rep: dict[tuple[str, str, str], int] = {}
        lines: list[str] = []
        for p in files:
            ins = inspect_payload(p, self.pipeline.t)
            for r in ins.replacements:
                key = (r.local, r.sent, r.kind)
                rep[key] = rep.get(key, 0) + r.count
            lines += [c.sent for c in ins.changes]
        out = [f"{len(files)} istek, {sum(rep.values())} değişiklik\n\n"]
        out.append("GERÇEK  →  MODELE GİDEN\n")
        for (local, sent, kind), n in sorted(rep.items(), key=lambda kv: -kv[1])[:40]:
            out.append(f"{local}  →  {sent}   [{kind} ×{n}]\n")
        if lines:
            out.append("\nGİDEN SATIR ÖRNEKLERİ\n")
            for s in list(dict.fromkeys(lines))[:8]:
                out.append(f"  {s.strip()[:140]}\n")
        return "".join(out)


class App(tk.Tk):
    def __init__(self, root_dir: Path, claude: str | None) -> None:
        super().__init__()
        self.title("mahlas")
        self.geometry("1180x720")
        self.configure(bg=BG)
        self.project = root_dir
        self.claude = claude
        self.session_id: str | None = None
        self.engine = Engine()
        self.engine.backend_factory = self._backend
        self.events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.busy = False
        self.mode = tk.StringVar(value="mahlas")
        self.edits = tk.BooleanVar(value=False)
        self.shadow_on = tk.BooleanVar(value=True)
        self.pending: tuple[Any, list[Any]] | None = None
        self.shadow: Any = None  # one shadow per conversation
        self.turns: list[Any] = []
        self._answer = ""
        self._prompt = ""
        self._build()
        self.mascot.step()
        self.after(60, self._pump)
        self.protocol("WM_DELETE_WINDOW", self._close)
        self._say("Merhaba. Aşağıya bir şey yaz; Claude'a seçili kipte gider.\n", "muted")

    # ------------------------------------------------------------------ layout

    def _build(self) -> None:
        head = tk.Frame(self, bg=BG)
        head.pack(fill="x", padx=16, pady=(12, 6))
        self.mascot = Mascot(head)
        self.mascot.pack(side="left", padx=(0, 14))
        titles = tk.Frame(head, bg=BG)
        titles.pack(side="left")
        tk.Label(titles, text="mahlas", bg=BG, fg=FG, font=("Segoe UI", 18, "bold")).pack(
            anchor="w"
        )
        self.where = tk.Label(titles, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9))
        self.where.pack(anchor="w")
        bar = tk.Frame(head, bg=BG)
        bar.pack(side="right")
        for m, label in LABELS.items():
            tk.Radiobutton(
                bar, text=label, value=m, variable=self.mode, bg=BG, fg=FG, selectcolor=PANEL,
                activebackground=BG, activeforeground=FG, command=self._mode_changed,
            ).pack(side="left", padx=4)  # fmt: skip
        tk.Checkbutton(
            bar, text="Gölge alan (yalnızca gerekli dosyalar)", variable=self.shadow_on, bg=BG,
            fg=MUTED, selectcolor=PANEL, activebackground=BG, activeforeground=FG,
        ).pack(side="left", padx=4)  # fmt: skip
        tk.Checkbutton(
            bar, text="Dosya düzenlemeye izin ver", variable=self.edits, bg=BG, fg=MUTED,
            selectcolor=PANEL, activebackground=BG, activeforeground=FG,
        ).pack(side="left", padx=10)  # fmt: skip
        for text, cmd in (
            ("Klasör…", self._pick),
            ("Adlar…", self._names),
            ("Yeni sohbet", self._new_chat),
        ):
            tk.Button(bar, text=text, command=cmd, bg=PANEL, fg=FG, relief="flat", padx=10).pack(
                side="left", padx=3
            )

        body = tk.PanedWindow(self, orient="horizontal", bg=BG, sashwidth=6, bd=0)
        body.pack(fill="both", expand=True, padx=16, pady=(4, 12))
        left = tk.Frame(body, bg=BG)
        right = tk.Frame(body, bg=BG)
        body.add(left, minsize=480, stretch="always")
        body.add(right, minsize=300, width=400)

        self.chat = tk.Text(left, bg=PANEL, fg=FG, font=MONO, wrap="word", bd=0, padx=12, pady=10,
                            state="disabled", insertbackground=FG)  # fmt: skip
        self.chat.pack(fill="both", expand=True)
        for tag, color in (("user", ACCENT), ("tool", MUTED), ("muted", MUTED), ("error", WARN),
                           ("ok", OK), ("assistant", FG)):  # fmt: skip
            self.chat.tag_configure(tag, foreground=color)
        self.chat.tag_configure("user", font=(MONO[0], MONO[1], "bold"))
        entry = tk.Frame(left, bg=BG)
        entry.pack(fill="x", pady=(8, 0))
        self.input = tk.Text(entry, height=3, bg=PANEL, fg=FG, font=MONO, bd=0, padx=10, pady=8,
                             insertbackground=FG, wrap="word")  # fmt: skip
        self.input.pack(side="left", fill="x", expand=True)
        self.input.bind("<Return>", self._enter)
        self.input.focus_set()
        self.send_btn = tk.Button(entry, text="Gönder", command=self.submit, bg=ACCENT, fg="white",
                                  relief="flat", padx=14, pady=10)  # fmt: skip
        self.send_btn.pack(side="left", padx=(8, 0), fill="y")

        side_head = tk.Frame(right, bg=BG)
        side_head.pack(fill="x")
        tk.Label(side_head, text="Modele giden", bg=BG, fg=FG, font=("Segoe UI", 11, "bold")).pack(
            side="left"
        )
        self.apply_btn = tk.Button(side_head, text="Değişiklikleri uygula", command=self._apply,
                                   bg=ACCENT, fg="white", relief="flat", padx=8)  # fmt: skip
        self.drop_btn = tk.Button(side_head, text="At", command=self._drop, bg=PANEL, fg=FG,
                                  relief="flat", padx=8)  # fmt: skip
        self.side = tk.Text(right, bg=PANEL, fg=FG, font=(MONO[0], 10), wrap="word", bd=0,
                            padx=10, pady=8, state="disabled")  # fmt: skip
        self.side.pack(fill="both", expand=True, pady=(4, 0))
        self.status = tk.Label(self, text="", bg=BG, fg=MUTED, anchor="w", font=("Segoe UI", 9))
        self.status.pack(fill="x", padx=16, pady=(0, 8))
        self._set_side(self._mode_help())
        self._refresh_header()

    def _mode_help(self) -> str:
        return {
            "direct": "Düz Claude: hiçbir şey araya girmez. Karşılaştırma için kullan.",
            "passthrough": "Proxy açık ama metin değişmez. Kurulumun etkisini ayırmak için.",
            "mahlas": "Her mesajdan sonra burada mahlas'ın neyi değiştirdiği görünür.",
        }[self.mode.get()]

    def _refresh_header(self) -> None:
        self.where.configure(text=str(self.project))

    # ------------------------------------------------------------------ helpers

    def _say(self, text: str, tag: str = "assistant") -> None:
        self.chat.configure(state="normal")
        self.chat.insert("end", text, tag)
        self.chat.configure(state="disabled")
        self.chat.see("end")

    def _set_side(self, text: str) -> None:
        self.side.configure(state="normal")
        self.side.delete("1.0", "end")
        self.side.insert("end", text)
        self.side.configure(state="disabled")

    def _enter(self, event: tk.Event) -> str | None:
        if int(event.state) & 0x1:  # Shift+Enter: a new line
            return None
        self.submit()
        return "break"

    def _reset_conversation(self) -> None:
        self.session_id = None
        self.shadow = None
        self.turns = []
        self._hide_plan_buttons()

    def _mode_changed(self) -> None:
        self._set_side(self._mode_help())
        self._reset_conversation()  # another route is a new conversation

    def _new_chat(self) -> None:
        self._reset_conversation()
        self.chat.configure(state="normal")
        self.chat.delete("1.0", "end")
        self.chat.configure(state="disabled")
        self._say("Yeni sohbet.\n", "muted")

    def _pick(self) -> None:
        d = filedialog.askdirectory(initialdir=str(self.project))
        if d:
            self.project = Path(d)
            self._reset_conversation()
            self.engine.stop()
            self._refresh_header()
            self._say(f"Klasör: {d}\n", "muted")

    def _close(self) -> None:
        self.engine.stop()
        self.destroy()

    # ------------------------------------------------------------------ one message

    def submit(self) -> None:
        prompt = self.input.get("1.0", "end").strip()
        if not prompt or self.busy:
            return
        if self.claude is None:
            path = filedialog.askopenfilename(title="claude programını seç")
            if not path:
                return
            self.claude = path
        self.input.delete("1.0", "end")
        self._hide_plan_buttons()
        self._say(f"› {prompt}\n", "user")
        self._answer = ""
        self._prompt = prompt
        self.busy = True
        self.mascot.busy = True
        self.send_btn.configure(state="disabled")
        threading.Thread(
            target=self._work, args=(prompt, self.mode.get(), self.project, self.session_id),
            daemon=True,
        ).start()  # fmt: skip

    def _backend(self, root: Path) -> Any:
        import os

        from mahlas.config import Config
        from mahlas.llm.backend import make_backend

        c = Config.load(root / "mahlas.toml").llm
        kind = (
            c.backend if c.backend != "null" else os.environ.get("MAHLAS_UI_LLM_BACKEND", "ollama")
        )
        model = c.model or os.environ.get("MAHLAS_UI_LLM", "")
        if not model:
            raise RuntimeError(
                "Yerel model ayarlı değil: mahlas.toml içinde [llm] backend ve model, "
                "ya da MAHLAS_UI_LLM / MAHLAS_UI_LLM_URL ortam değişkenleri gerekli."
            )
        url = os.environ.get("MAHLAS_UI_LLM_URL") or c.base_url
        return make_backend(kind, url, model, allow_remote=c.allow_remote, timeout=c.timeout_s)

    def _prepare(self, project: Path, prompt: str) -> tuple[Any, str]:
        """Local model, before Claude starts: pick files, keep one shadow for the conversation,
        and write the task from the conversation so far."""
        import asyncio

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
        backend = self._backend(project)
        assert self.engine.pipeline is not None
        t = self.engine.pipeline.t
        recent = " ".join(x.user for x in self.turns[-2:])
        ask = f"{recent}\n{prompt}".strip()

        async def run() -> tuple[Any, str]:
            try:
                # First: a word of the task that also occurs in a file must not get an alias.
                self.events.put(("status", "Yerel model görevdeki kelimelere bakıyor..."))
                names = await settle_words(backend, t, project, prompt, cfg)
                self.events.put(("status", "Yerel model gerekli dosyaları seçiyor..."))
                try:
                    sel = await select_files(backend, ask, project, files)
                except SelectionError:
                    if self.shadow is None:
                        raise
                    sel = None  # a follow-up may need nothing new
                if self.shadow is None:
                    self.shadow = build_shadow(
                        project, t, [], neutral_dest(t),
                        never=cfg.shadow.never, hide_comments=cfg.shadow.hide_comments,
                    )  # fmt: skip
                if sel is not None:
                    show = None
                    if cfg.shadow.partial:
                        self.events.put(("status", "Yerel model gerekli parçaları seçiyor..."))
                        have = set(self.shadow.manifest_real())
                        new = [p for p in sel.paths if p not in have]
                        show = await parts_of(backend, ask, project, new)
                    self.shadow.add_files(t, sel.paths, show)
                self.events.put(("status", "Yerel model görevi yazıyor..."))
                task = await write_brief(backend, self.turns, prompt)
                if cfg.shadow.narrow_task:
                    task, dropped = await drop_background(backend, task)
                    if dropped:
                        out = "\n  ".join(dropped)
                        note = f"Claude'a gönderilmeyen cümleler:\n  {out}\n"
                        self.events.put(("item", Item("text", note)))
                if task != prompt:  # the brief may have words of its own
                    names += await settle_words(backend, t, project, task, cfg)
                if names:
                    note = (
                        f"Ad sayılıp gizlendi: {', '.join(names)}. Yanlışsa 'Adlar…'dan kaldır.\n"
                    )
                    self.events.put(("item", Item("note", note)))
                return sel, task
            finally:
                await backend.aclose()

        sel, task = asyncio.run(run())
        sh = self.shadow
        lines = "".join(f"  {p}{self._shown(sh, p)}\n" for p in sh.manifest_real())
        skipped = "".join(f"  atlanan: {p} ({why})\n" for p, why in sh.skipped[-5:])
        self.events.put(
            ("item", Item("text", f"Gölge alan: {len(sh.manifest)} dosya\n{lines}{skipped}"))
        )
        if task != prompt:
            self.events.put(("item", Item("note", f"Claude'a giden görev: {task}\n")))
        return sh, task

    def _run_claude(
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
                self.events.put(("item", item))
        proc.wait()
        return session, "\n".join(texts)

    def _run_in_shadow(self, task: str, project: Path, shadow: Any, url: str | None) -> None:
        """Claude works in the shadow; files it finds missing are added and it goes on."""
        from mahlas.shadow import needs

        assert self.engine.pipeline is not None
        t = self.engine.pipeline.t
        session: str | None = None
        message = task + needs.NOTE
        for _ in range(needs.MAX_ROUNDS + 1):
            session, reply = self._run_claude(
                message, shadow.work, url, session, edits=True, shell=False
            )
            wanted = needs.take(shadow, t, reply)
            if not wanted:
                return
            self.events.put(("status", "Claude eksik dosya istedi, yerel model arıyor..."))
            added, parts = self._add_needed(project, shadow, t, wanted)
            names = "".join(f"  + {p}{self._shown(shadow, p)}\n" for p in added)
            names += "".join(f"  + {p}: yeni bölüm{self._shown(shadow, p)}\n" for p in parts)
            names = names or "  (bulunamadı)\n"
            self.events.put(("item", Item("text", f"\nClaude'un istediği dosyalar:\n{names}")))
            self.events.put(("status", "Claude devam ediyor..."))
            message = needs.follow_up(len(added), len(parts))

    @staticmethod
    def _shown(sh: Any, rel: str) -> str:
        """ " (41 / 680 satır)" for a file that is shown in part."""
        meta = next(m for m in sh.manifest.values() if m["real"] == rel)
        spans = meta["spans"]
        hidden = sum(b - a for a, b in spans if b - a > 1)
        seen = sum(1 for a, b in spans if b - a == 1)
        return f"  ({seen} satır görünüyor, {hidden} satır gizli)" if hidden else ""

    def _names(self) -> None:
        """Which guessed names stay hidden, plus names the scan does not know."""
        from mahlas.ui.names import decide, guessed

        if self.busy:
            return
        rows = guessed(self.project)
        win = tk.Toplevel(self, bg=BG)
        win.title("Gizlenen adlar")
        win.geometry("460x560")
        tk.Label(
            win, bg=BG, fg=FG, justify="left", wraplength=420, anchor="w",
            text="Tarama bu adları tahminle gizliyor. Claude'un görebileceği adların seçimini "
            "kaldır." if rows else "Henüz tahmin edilen ad yok. İlk mesajda proje taranır.",
        ).pack(fill="x", padx=14, pady=(12, 6))  # fmt: skip
        box = tk.Listbox(
            win, selectmode="multiple", bg=PANEL, fg=FG, font=MONO, bd=0, selectbackground=ACCENT,
            exportselection=False, activestyle="none",
        )  # fmt: skip
        box.pack(fill="both", expand=True, padx=14)
        for name, count in rows:
            box.insert("end", f"{name}  ×{count}")
        box.selection_set(0, "end")
        tk.Label(win, text="Gizlenecek başka adlar (virgülle ayır):", bg=BG, fg=MUTED).pack(
            anchor="w", padx=14, pady=(10, 2)
        )
        extra = tk.Entry(win, bg=PANEL, fg=FG, font=MONO, bd=0, insertbackground=FG)
        extra.pack(fill="x", padx=14, ipady=5)

        def save() -> None:
            keep = set(box.curselection())  # type: ignore[no-untyped-call]
            more = [x.strip() for x in extra.get().split(",") if len(x.strip()) >= 3]
            hide = [n for i, (n, _) in enumerate(rows) if i in keep] + more
            decide(self.project, hide, [n for i, (n, _) in enumerate(rows) if i not in keep])
            win.destroy()
            self.engine.stop()  # the next message starts with the new names
            self._new_chat()
            self._say(f"{len(hide)} ad gizli kalacak. Yeni sohbet başladı.\n", "ok")

        tk.Button(
            win, text="Kaydet", command=save, bg=ACCENT, fg="white", relief="flat", padx=14
        ).pack(anchor="e", padx=14, pady=12)

    def _add_needed(
        self, project: Path, shadow: Any, t: Any, wanted: list[str]
    ) -> tuple[list[str], list[str]]:
        """Adds what Claude asked for. Returns the new files and the files with new parts."""
        import asyncio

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
        backend = self._backend(project)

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

    def _work(self, prompt: str, mode: Mode, project: Path, session: str | None) -> None:
        started = time.time()
        shadow: Any = None
        try:
            url = self.engine.url(mode, project, lambda m: self.events.put(("status", m)))
            use_shadow = mode == "mahlas" and self.shadow_on.get()
            task = prompt
            if use_shadow:
                shadow, task = self._prepare(project, prompt)
            self.events.put(("status", f"Claude çalışıyor ({LABELS[mode]})..."))
            if self.engine.pipeline is not None:
                self.engine.pipeline.reverse_tools = not use_shadow
            if shadow is None:
                self._run_claude(prompt, project, url, session, edits=self.edits.get())
            else:
                self._run_in_shadow(task, project, shadow, url)
            if shadow is not None:
                from mahlas.shadow.workspace import plan_changes

                assert self.engine.pipeline is not None
                changes = plan_changes(shadow, self.engine.pipeline.t)
                self.events.put(("plan", (shadow, changes)))
            elif mode == "mahlas":
                self.events.put(("side", self.engine.what_left(project, started - 1)))
            else:
                self.events.put(("side", self._mode_help()))
        except Exception as e:  # the window must survive anything
            self.events.put(("item", Item("error", f"{type(e).__name__}: {e}")))
        self.events.put(("done", None))

    def _show_plan(self, shadow: Any, changes: list[Any]) -> None:
        if not changes:
            self._set_side("Claude hiçbir dosyayı değiştirmedi.\n")
            return
        self.pending = (shadow, changes)
        out = [f"{len(changes)} dosya değişti (gerçek adlarıyla, yalnızca burada):\n\n"]
        for c in changes:
            tag = {
                "modify": "DEĞİŞTİ",
                "create": "YENİ",
                "delete": "SİLİNDİ",
                "conflict": "ÇAKIŞMA",
            }[c.kind]
            out.append(f"[{tag}] {c.real}" + (f"  — {c.reason}" if c.reason else "") + "\n")
            if c.diff:
                out.append(c.diff[:3000] + "\n")
            out.append("\n")
        self._set_side("".join(out))
        self.apply_btn.pack(side="right", padx=(4, 0))
        self.drop_btn.pack(side="right")

    def _hide_plan_buttons(self) -> None:
        self.pending = None
        self.apply_btn.pack_forget()
        self.drop_btn.pack_forget()

    def _apply(self) -> None:
        if self.pending is None:
            return
        from mahlas.shadow.workspace import apply_changes

        shadow, changes = self.pending
        deletes = [c.real for c in changes if c.kind == "delete"]
        allow = bool(deletes) and messagebox.askyesno(
            "mahlas", "Bu dosyalar silinecek:\n" + "\n".join(deletes) + "\n\nSilinsin mi?"
        )
        done = apply_changes(self.project, changes, shadow, allow_delete=allow)
        shadow.rebase(changes, done)
        if self.turns:
            self.turns[-1].applied = list(done)
        skipped = [c.real for c in changes if c.real not in done]
        self._say(f"Uygulandı: {', '.join(done) or 'hiçbiri'}\n", "ok")
        if skipped:
            self._say(f"Uygulanmayan: {', '.join(skipped)}\n", "error")
        self._hide_plan_buttons()
        self._set_side("Uygulandı. Testleri gerçek klasörde çalıştır.\n")

    def _drop(self) -> None:
        self._hide_plan_buttons()
        self._set_side("Değişiklikler atıldı, gerçek dosyalar olduğu gibi.\n")

    def _pump(self) -> None:
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "status":
                    self.status.configure(text=payload)
                elif kind == "side":
                    self._set_side(payload)
                elif kind == "plan":
                    self._show_plan(*payload)
                elif kind == "done":
                    if self.shadow is not None:
                        from mahlas.shadow.brief import Turn

                        self.turns.append(Turn(self._prompt, self._answer))
                    self.busy = False
                    self.mascot.busy = False
                    self.send_btn.configure(state="normal")
                    self.status.configure(text="")
                elif kind == "item":
                    self._show(payload)
        except queue.Empty:
            pass
        self.after(60, self._pump)

    def _show(self, it: Item) -> None:
        if it.kind == "init":
            self.session_id = it.session_id or self.session_id
        elif it.kind == "text":
            self._say(it.text + "\n", "assistant")
        elif it.kind == "tool":
            self._say(f"● {it.text}\n", "tool")
        elif it.kind == "note":
            self._say(it.text, "muted")
        elif it.kind == "result":
            self._answer = it.text
            self.session_id = it.session_id or self.session_id
            self._say(f"({it.cost:.3f} $)\n\n", "muted")
        elif it.kind == "error":
            self._say(f"Hata: {it.text}\n\n", "error")


def run(project: Path, claude: str | None) -> None:
    app = App(project, claude)
    if claude is None:
        messagebox.showinfo("mahlas", "`claude` PATH'te bulunamadı. İlk mesajda yolunu soracağım.")
    app.mainloop()
