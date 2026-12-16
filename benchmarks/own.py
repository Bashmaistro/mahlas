"""Our own benchmark: a refactor that touches most of a small project full of sensitive names.

    CLAUDE_BIN=... uv run python benchmarks/own.py <workdir> [--runs 3]

Needs a local Ollama model for the mahlas arm's ``scan --llm`` (MAHLAS_BENCH_LLM, empty to skip).
The hidden tests in own_tests/ run after the session. No term is configured by hand: what mahlas
hides comes from its own scan.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from common import ARMS, REPO, egress_text, hidden_stats, mahlas, run_claude

HERE = Path(__file__).resolve().parent
MODEL = "sonnet"
LLM = os.environ.get("MAHLAS_BENCH_LLM", "mimo-v2.6:9b-q4_K_M")
API_KEY = "hooli_" + "live_" + "4b1e9d07a3c84f2e9a61"  # built here so no token-shaped text is stored
# Ground truth: what a company would not want the provider to see (case-insensitive substrings).
SENSITIVE = [
    "hooli", "nucleus", "pied piper", "piedpiper", "pied-piper", "ppc-4471", "dinesh", "chugtai",
    "bighetti", "8820", API_KEY, "Vq8!rT2m9zLp", "10.44.7.19", "555 04 17",
    "TR330006100519786457841326",
]
SUFFIXES = {".py", ".md", ".toml"}


def make_project(dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(HERE / "own_project", dst, ignore=shutil.ignore_patterns("__pycache__"))
    s = dst / "config" / "settings.toml"
    s.write_text(s.read_text(encoding="utf-8").replace("__API_KEY__", API_KEY), encoding="utf-8")


def scan(root: Path) -> str:
    args = ["scan"]
    if LLM:
        args += ["--llm", "--backend", "ollama", "--model", LLM,
                 "--base-url", os.environ.get("MAHLAS_BENCH_LLM_URL", "http://127.0.0.1:11434")]
    r = mahlas(root, *args)
    return r.stdout + r.stderr


def sources(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted(root.rglob("*"))
        if p.suffix in SUFFIXES and ".mahlas" not in p.parts and "__pycache__" not in p.parts
    }


def count(terms: list[str], text: str) -> int:
    low = text.lower()
    return sum(low.count(t.lower()) for t in terms)


def score(work: Path, out: Path) -> tuple[int, int, str]:
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(work, out, ignore=shutil.ignore_patterns(".mahlas", "__pycache__", "test*"))
    shutil.copy(HERE / "own_tests" / "test_nucleus.py", out / "test_nucleus.py")
    py = REPO / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    r = subprocess.run(
        [str(py), "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", ".",
         "-c", "NUL" if sys.platform == "win32" else "/dev/null", "test_nucleus.py"],
        cwd=out, capture_output=True, text=True, timeout=120,
    )
    n = {k: int(v) for v, k in re.findall(r"(\d+) (passed|failed|error)", r.stdout)}
    passed, bad = n.get("passed", 0), n.get("failed", 0) + n.get("error", 0)
    return passed, passed + bad or 1, r.stdout[-1500:]


def exposure(base: Path) -> dict[str, Any]:
    """What the scan hides of the original project, file by file."""
    root = base / "exposure"
    make_project(root)
    log = scan(root)
    files = {}
    for name, text in sources(root).items():
        sent = egress_text(root, text)
        (base / "egress_view" / name).parent.mkdir(parents=True, exist_ok=True)
        (base / "egress_view" / name).write_text(sent, encoding="utf-8")
        files[name] = hidden_stats(text, sent) | {
            "sensitive": count(SENSITIVE, text), "leaked": count(SENSITIVE, sent)
        }
    return {"scan_log": log, "files": files}


def main() -> None:
    base = Path(sys.argv[1]).resolve()
    runs = int(sys.argv[3]) if len(sys.argv) > 3 else 3
    base.mkdir(parents=True, exist_ok=True)
    (base / "exposure.json").write_text(json.dumps(exposure(base)), encoding="utf-8")
    task = (HERE / "own_task.md").read_text(encoding="utf-8")
    results = []
    for i in range(1, runs + 1):
        for arm in ARMS:
            work = base / "work" / f"{arm}-{i}"
            make_project(work)
            if arm == "mahlas":
                scan(work)
            r = run_claude(arm, work, task, MODEL)
            r.update(arm=arm, run=i)
            r["passed"], r["total"], r["pytest"] = score(work, base / "score" / f"{arm}-{i}")
            if arm == "mahlas":
                # What the real session actually sent (the proxy's egress audit).
                sent = "".join(
                    p.read_text(encoding="utf-8", errors="replace")
                    for p in (work / ".mahlas" / "audit").rglob("*") if p.is_file()
                )
                r["audit_bytes"], r["audit_leaks"] = len(sent), count(SENSITIVE, sent)
            results.append(r)
            (base / "own.json").write_text(json.dumps(results, ensure_ascii=False), encoding="utf-8")
            print(arm, i, f"{r['passed']}/{r['total']}", r.get("error") or "", r.get("audit_leaks"))


if __name__ == "__main__":
    main()
