"""Aider polyglot benchmark (Python exercises), with and without mahlas.

    git clone https://github.com/Aider-AI/polyglot-benchmark <dir>/polyglot
    CLAUDE_BIN=... uv run python benchmarks/polyglot.py <dir>/polyglot <workdir>

The model sees only the stub and the instructions; the exercise's tests are kept out of the
working folder and run afterwards. One attempt per exercise (aider allows two, so these
numbers are not comparable with aider's leaderboard).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from common import ARMS, REPO, egress_text, hidden_stats, mahlas, run_claude, scan_args

MODEL = "sonnet"


def score(work: Path, ex: Path, files: list[str], tests: list[str], out: Path) -> tuple[int, int]:
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    for f in files:
        shutil.copy(work / f, out / f)
    for f in tests:
        shutil.copy(ex / f, out / f)
    py = REPO / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    try:
        r = subprocess.run(
            [str(py), "-I", "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", ".",
             "-c", "NUL" if sys.platform == "win32" else "/dev/null", *tests],
            cwd=out, capture_output=True, text=True, timeout=120,
        )
    except subprocess.TimeoutExpired:
        return 0, 1
    n = {k: int(v) for v, k in re.findall(r"(\d+) (passed|failed|error)", r.stdout)}
    passed, bad = n.get("passed", 0), n.get("failed", 0) + n.get("error", 0)
    return passed, passed + bad or 1


def one(ex: Path, arm: str, base: Path) -> dict[str, Any]:
    meta = json.loads((ex / ".meta" / "config.json").read_text(encoding="utf-8"))["files"]
    files, tests = meta["solution"], meta["test"]
    work = base / "work" / arm / ex.name
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    for f in files:
        shutil.copy(ex / f, work / f)
    docs = "\n\n".join(p.read_text(encoding="utf-8") for p in sorted((ex / ".docs").glob("*.md")))
    (work / "README.md").write_text(docs, encoding="utf-8")
    if arm == "mahlas":
        mahlas(work, *scan_args())
    prompt = (f"Implement the exercise described in README.md by editing {', '.join(files)}. "
              "Keep the existing names and signatures. Do not create other files.")
    r = run_claude(arm, work, prompt, MODEL)
    r.pop("result", None)
    r["passed"], r["total"] = score(work, ex, files, tests, base / "score" / arm / ex.name)
    r.update(exercise=ex.name, arm=arm, solved=r["passed"] == r["total"])
    return r


def main() -> None:
    src, base = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    exercises = sorted((src / "python" / "exercises" / "practice").iterdir())
    if len(sys.argv) > 3:  # optional: a comma-separated subset, to repeat noisy exercises
        exercises = [e for e in exercises if e.name in sys.argv[3].split(",")]
    base.mkdir(parents=True, exist_ok=True)
    results_file = base / "polyglot.jsonl"
    done = set()
    if results_file.exists():
        for line in results_file.read_text(encoding="utf-8").splitlines():
            d = json.loads(line)
            if not d.get("error"):
                done.add((d["exercise"], d["arm"]))
    jobs = [(ex, arm) for ex in exercises for arm in ARMS if (ex.name, arm) not in done]
    with ThreadPoolExecutor(4) as pool, results_file.open("a", encoding="utf-8") as out:
        for r in pool.map(lambda j: one(j[0], j[1], base), jobs):
            out.write(json.dumps(r, ensure_ascii=False) + "\n")
            out.flush()
            print(r["exercise"], r["arm"], f"{r['passed']}/{r['total']}", r.get("error") or "")

    # What mahlas would hide of each task's text (README + stub), measured on the mahlas copy
    # after putting the original stub back.
    if "mahlas" not in ARMS:
        return
    hidden = {}
    for ex in exercises:
        work = base / "work" / "mahlas" / ex.name
        meta = json.loads((ex / ".meta" / "config.json").read_text(encoding="utf-8"))["files"]
        parts = {"docs": (work / "README.md").read_text(encoding="utf-8"),
                 "code": "\n".join((ex / f).read_text(encoding="utf-8") for f in meta["solution"])}
        hidden[ex.name] = {k: hidden_stats(v, egress_text(work, v)) for k, v in parts.items()}
    (base / "polyglot_hidden.json").write_text(json.dumps(hidden), encoding="utf-8")


if __name__ == "__main__":
    main()
