"""Build a pseudonymized copy of some files, then turn edits to it into edits of the real files.

The transform never adds or removes newlines (ARCHITECTURE §4.10), so line *i* of the shadow
baseline is line *i* of the real file. A change is therefore a set of line hunks, and only the
changed lines are reversed. Lines nobody touched are never rewritten (they may hold secrets that
exist only as placeholders in the shadow, and only in memory in the proxy).
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import tempfile
import time
from dataclasses import dataclass, field
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath
from typing import Any

from mahlas.core.detectors.secrets import PLACEHOLDER_RE
from mahlas.core.transform import Transformer
from mahlas.shadow import partial

IGNORED_PARTS = {"__pycache__", ".git", ".mahlas", "node_modules", ".pytest_cache"}


@dataclass
class Shadow:
    root: Path
    dir: Path
    manifest: dict[str, dict[str, Any]]
    """Shadow path -> {"real": path, "sha": of the real file, "spans": see partial.py}."""
    skipped: list[tuple[str, str]] = field(default_factory=list)
    never: list[str] = field(default_factory=list)
    """Glob patterns of files that never enter the shadow (`[shadow] never`)."""
    hide_comments: bool = False

    def manifest_real(self) -> list[str]:
        return [m["real"] for m in self.manifest.values()]

    def _save(self) -> None:
        (self.dir / "manifest.json").write_text(
            json.dumps({"manifest": self.manifest, "skipped": self.skipped}), encoding="utf-8"
        )

    def _write(
        self, t: Transformer, rel: str, data: bytes, show: list[tuple[int, int]] | None = None
    ) -> tuple[str, partial.Spans] | None:
        """Write the shown part of one file, pseudonymized, to work/ and base/. Returns its shadow
        path and spans, or None (with a reason in ``skipped``)."""
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            self.skipped.append((rel, "not UTF-8 text"))
            return None
        shadow_text = t.forward(text)
        shadow_rel = "/".join(t.forward(part) for part in rel.split("/"))
        if (
            t.reverse(shadow_text) != text
            or "/".join(t.reverse(x) for x in shadow_rel.split("/")) != rel
        ):
            self.skipped.append((rel, "does not round-trip"))
            return None
        if shadow_rel in self.manifest and self.manifest[shadow_rel]["real"] != rel:
            self.skipped.append((rel, "pseudonymized path collides with another file"))
            return None
        lines = text.split("\n")
        whole = partial.has_marker(text)  # a file that talks about markers is not cut
        spans = partial.spans_for(
            rel, lines, None if whole else show, self.hide_comments and not whole
        )
        shown = partial.render(shadow_text.split("\n"), spans)
        for d in (self.work, self.base):
            out = d / shadow_rel
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(shown.encode("utf-8"))
        return shadow_rel, spans

    def refresh(self, t: Transformer) -> None:
        """Files nobody edited in the shadow follow the real file if the user changed it."""
        for key, meta in list(self.manifest.items()):
            real = self.root / meta["real"]
            if not real.is_file():
                continue
            data = real.read_bytes()
            if _sha(data) == meta["sha"]:
                continue
            try:
                untouched = (self.work / key).read_bytes() == (self.base / key).read_bytes()
            except OSError:
                continue
            if not untouched:
                continue
            if any(b - a > 1 for a, b in meta["spans"]):
                # Hidden parts moved. Drop it: this message may pick it again.
                del self.manifest[key]
                for d in (self.work, self.base):
                    (d / key).unlink(missing_ok=True)
                continue
            got = self._write(t, meta["real"], data)
            if got is not None and got[0] == key:
                meta["sha"], meta["spans"] = _sha(data), got[1]
        self._save()

    def is_never(self, rel: str) -> bool:
        return any(fnmatch(rel, p) or fnmatch(rel, p.rstrip("/") + "/*") for p in self.never)

    def add_files(
        self,
        t: Transformer,
        rels: list[str],
        show: dict[str, list[tuple[int, int]]] | None = None,
    ) -> None:
        """Add files to the shadow (the ones already in it are left alone). ``show``: for a file
        that is only shown in part, the line ranges of that part."""
        self.refresh(t)
        have = {m["real"] for m in self.manifest.values()}
        for raw in rels:
            rel = _safe_rel(raw)
            if rel is None:
                self.skipped.append((raw, "path outside the project"))
                continue
            if rel in have:
                continue
            if self.is_never(rel):
                self.skipped.append((rel, "never given to Claude ([shadow] never)"))
                continue
            f = (self.root / rel).resolve()
            if self.root.resolve() not in f.parents or not f.is_file():
                self.skipped.append((rel, "not a file in the project"))
                continue
            data = f.read_bytes()
            got = self._write(t, rel, data, (show or {}).get(rel))
            if got is not None:
                self.manifest[got[0]] = {"real": rel, "sha": _sha(data), "spans": got[1]}
                have.add(rel)
        self._save()

    def hidden_parts(self, rel: str) -> dict[int, tuple[int, int]]:
        """Part number -> real line range, for a file of the shadow (real path)."""
        for key, meta in self.manifest.items():
            if meta["real"] == rel:
                base = (self.base / key).read_text(encoding="utf-8").split("\n")
                return {
                    int(m.group(1)): tuple(meta["spans"][i])
                    for i, line in enumerate(base)
                    if (m := partial.MARKER.match(line))
                }
        return {}

    def reveal(
        self, t: Transformer, rel: str, number: int, show: list[tuple[int, int]] | None = None
    ) -> bool:
        """Show more of a file already in the shadow. Edits made so far are kept."""
        for key, meta in self.manifest.items():
            real = self.root / rel
            if meta["real"] != rel or not real.is_file():
                continue
            data = real.read_bytes()
            if _sha(data) != meta["sha"]:
                return False  # the plan will report the conflict
            shadow_lines = t.forward(data.decode("utf-8")).split("\n")
            base, work = (
                (d / key).read_bytes().decode("utf-8", "replace") for d in (self.base, self.work)
            )
            got = partial.reveal(base, work, meta["spans"], number, shadow_lines, show)
            if got is None:
                return False
            (self.base / key).write_bytes(got[0].encode("utf-8"))
            (self.work / key).write_bytes(got[1].encode("utf-8"))
            meta["spans"] = got[2]
            self._save()
            return True
        return False

    def rebase(self, changes: list[Change], applied: list[str]) -> None:
        """After ``apply_changes``: the applied edits become the new baseline."""
        for c in changes:
            if c.real not in applied:
                continue
            if c.kind == "delete":
                self.manifest.pop(c.shadow, None)
                (self.base / c.shadow).unlink(missing_ok=True)
                continue
            target = self.root / c.real
            data = target.read_bytes()
            spans = c.spans or [(i, i + 1) for i in range(data.count(b"\n") + 1)]
            self.manifest[c.shadow] = {"real": c.real, "sha": _sha(data), "spans": spans}
            dst = self.base / c.shadow
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes((self.work / c.shadow).read_bytes())
        self._save()

    @property
    def work(self) -> Path:
        return self.dir / "work"

    @property
    def base(self) -> Path:
        return self.dir / "base"


@dataclass
class Change:
    kind: str  # modify | create | delete | conflict
    real: str
    shadow: str
    old_text: str = ""
    new_text: str = ""
    reason: str = ""
    real_sha: str = ""
    spans: partial.Spans = field(default_factory=list)

    @property
    def diff(self) -> str:
        lines = difflib.unified_diff(
            self.old_text.split("\n"),
            self.new_text.split("\n"),
            f"a/{self.real}",
            f"b/{self.real}",
            lineterm="",
            n=2,
        )
        return "\n".join(lines)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_rel(rel: str) -> str | None:
    """A clean relative posix path inside the project, or None."""
    p = PurePosixPath(rel.replace("\\", "/"))
    if p.is_absolute() or not p.parts or any(x in ("..", "") for x in p.parts):
        return None
    if ":" in p.parts[0]:  # a drive letter
        return None
    return p.as_posix()


def _ignored(rel: str) -> bool:
    parts = PurePosixPath(rel).parts
    return any(x in IGNORED_PARTS for x in parts) or rel.endswith((".pyc", ".pyo"))


def neutral_dest(t: Transformer) -> Path:
    """A folder whose full path the transform leaves alone.

    Claude Code puts its working directory in the request and uses it in tool calls. In a shadow
    workspace those calls are not reversed, so a path that contains a term (a user name, say, or a
    word the strict policy does not know) would come back as an alias and point nowhere.
    """
    candidates = [Path(Path.cwd().anchor) / "ms", Path(tempfile.gettempdir()) / "ms"]
    for c in candidates:
        probe = str(c / "260101000000" / "work" / "x.py")
        if t.forward(probe) == probe:
            return c
    raise RuntimeError("no folder with a neutral path is available for a shadow workspace")


def build_shadow(
    root: Path,
    t: Transformer,
    rels: list[str],
    dest: Path,
    *,
    never: list[str] | None = None,
    hide_comments: bool = False,
) -> Shadow:
    # 12 digits: a longer run of digits can look like a card number to the leak guard.
    sid = time.strftime("%y%m%d%H%M%S")
    while (dest / sid).exists():
        sid = str(int(sid) + 1)
    sh = Shadow(root, dest / sid, {}, never=never or [], hide_comments=hide_comments)
    if t.forward(str(sh.work / "x.py")) != str(sh.work / "x.py"):
        raise RuntimeError("the shadow folder path would be changed by the transform")
    sh.work.mkdir(parents=True)
    sh.base.mkdir(parents=True)
    sh.add_files(t, rels)
    return sh


def _placeholders(text: str) -> set[str]:
    return {m.group() for m in PLACEHOLDER_RE.finditer(text)}


def _unrestorable(old: str, new: str) -> bool:
    """New text holds a secret placeholder that the real file does not already have."""
    return bool(_placeholders(new) - _placeholders(old))


def _modify(sh: Shadow, t: Transformer, key: str, meta: dict[str, Any]) -> Change | None:
    base = (sh.base / key).read_text(encoding="utf-8")
    try:
        edited = (sh.work / key).read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return Change("conflict", meta["real"], key, reason="edited file is not UTF-8 text")
    if edited == base:
        return None
    real_path = sh.root / meta["real"]
    real_bytes = real_path.read_bytes() if real_path.is_file() else b""
    old = real_bytes.decode("utf-8", "replace")
    if _sha(real_bytes) != meta["sha"]:
        return Change(
            "conflict",
            meta["real"],
            key,
            old,
            reason="real file changed since the shadow was built",
        )
    # base and edited are read with universal newlines, the real file is not.
    eol = "\r" if old.count("\r\n") * 2 > old.count("\n") else ""
    try:
        lines, spans = partial.splice(
            old.split("\n"), base.split("\n"), edited.split("\n"), meta["spans"], t.reverse, eol
        )
    except partial.HiddenPartChanged:
        return Change("conflict", meta["real"], key, old, reason="a hidden part was changed")
    new = "\n".join(lines)
    if _unrestorable(old, new):
        return Change(
            "conflict",
            meta["real"],
            key,
            old,
            reason="a secret placeholder cannot be restored (values live only in memory)",
        )
    return Change("modify", meta["real"], key, old, new, real_sha=meta["sha"], spans=spans)


def plan_changes(sh: Shadow, t: Transformer) -> list[Change]:
    out: list[Change] = []
    present: set[str] = set()
    for f in sorted(sh.work.rglob("*")):
        if not f.is_file():
            continue
        key = f.relative_to(sh.work).as_posix()
        if _ignored(key):
            continue
        present.add(key)
        if key in sh.manifest:
            c = _modify(sh, t, key, sh.manifest[key])
            if c:
                out.append(c)
            continue
        real = _safe_rel("/".join(t.reverse(x) for x in key.split("/")))
        if real is None:
            out.append(Change("conflict", key, key, reason="path does not map to a project path"))
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            out.append(Change("conflict", real, key, reason="new file is not UTF-8 text"))
            continue
        new = t.reverse(text)
        if partial.has_marker(text):
            out.append(Change("conflict", real, key, reason="the new file copies a hidden part"))
        elif (sh.root / real).exists():
            out.append(Change("conflict", real, key, reason="a file with this name already exists"))
        elif _unrestorable("", new):
            out.append(
                Change(
                    "conflict",
                    real,
                    key,
                    reason="a secret placeholder cannot be restored (values live only in memory)",
                )
            )
        else:
            out.append(Change("create", real, key, "", new))
    for key, meta in sh.manifest.items():
        if key in present:
            continue
        real_path = sh.root / meta["real"]
        data = real_path.read_bytes() if real_path.is_file() else b""
        if _sha(data) != meta["sha"]:
            out.append(
                Change(
                    "conflict",
                    meta["real"],
                    key,
                    reason="real file changed since the shadow was built",
                )
            )
        else:
            out.append(
                Change(
                    "delete",
                    meta["real"],
                    key,
                    data.decode("utf-8", "replace"),
                    "",
                    real_sha=meta["sha"],
                )
            )
    return out


def apply_changes(
    root: Path, changes: list[Change], sh: Shadow | None = None, *, allow_delete: bool = False
) -> list[str]:
    """Write the plan. Conflicts are skipped; deletions only with ``allow_delete``."""
    done: list[str] = []
    base = root.resolve()
    for c in changes:
        rel = _safe_rel(c.real)
        if c.kind == "conflict" or rel is None:
            continue
        target = (root / rel).resolve()
        if base not in target.parents:
            continue
        if c.kind == "delete":
            if allow_delete and target.is_file() and _sha(target.read_bytes()) == c.real_sha:
                target.unlink()
                done.append(rel)
            continue
        if c.kind == "modify" and (not target.is_file() or _sha(target.read_bytes()) != c.real_sha):
            continue  # changed while the plan was on screen
        if c.kind == "create" and target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".mahlas-tmp")
        tmp.write_bytes(c.new_text.encode("utf-8"))
        os.replace(tmp, target)
        done.append(rel)
    return done
