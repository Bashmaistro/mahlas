"""Claude Code asks for files that are missing from the shadow (ARCHITECTURE §10.5).

A small local model cannot find every file a task needs in one try. Claude, who does the work,
notices what is missing: it writes that down, the local model finds the real files, and their
pseudonymized copies are added before Claude goes on.
"""

from __future__ import annotations

import re

from mahlas.core.transform import Transformer
from mahlas.shadow.workspace import Shadow

FILE = "NEEDED_FILES.txt"
MAX_ROUNDS = 3
MAX_LINES = 20
NOTE = (
    f"\n\n(This folder holds only a part of the project. If the task needs an existing file that "
    f"is not here, do not guess its content and do not leave that part out: write one line per "
    f"missing file into {FILE} in this folder (its likely path or the names to search for), and "
    f"end your turn. Long files are shown in part: a line like [[ 90 lines hidden, part 3 ]] "
    f"stands for lines that exist but that you do not see. Leave these lines exactly as and where "
    f"they are, and edit around them. Ask for a hidden part only if you cannot do the task without "
    f"it, in the same file: `path: part 3`, or `path: name` for the part with that name. Ask for "
    f"everything at once, in that file and not only in your answer. It is then added and you "
    f"continue.)"
)
# Claude sometimes asks for a hidden part in its answer and forgets the file.
_IN_REPLY = re.compile(
    r"([\w./\\-]+\.\w+)[`'\"*]*\s*:\s*[`'\"*]*(parts?\s+\d+(?:\s*(?:,|and|-)\s*\d+)*)"
)
    r"([\w./\\-]+\.\w+)[`'\"*]*\s*:\s*[`'\"*]*(parts?\s+\d+(?:\s*(?:,|and|-)\s*\d+)*)"
)


def take(sh: Shadow, t: Transformer, reply: str = "") -> list[str]:
    """The request with real names: the lines of the file, and ``path: part 3`` in the answer.
    Removes the file: it is not part of the project."""
    f = sh.work / FILE
    text = ""
    if f.is_file():
        text = f.read_text(encoding="utf-8", errors="ignore")
        f.unlink()
    lines = [*text.splitlines(), *(f"{m[1]}: {m[2]}" for m in _IN_REPLY.finditer(reply))]
    return list(dict.fromkeys(t.reverse(x.strip())[:200] for x in lines if x.strip()))[:MAX_LINES]


def follow_up(files: int, parts: int) -> str:
    """Sent to Claude after a request. Names no file: the folder shows them."""
    if files or parts:
        return (
            f"{files} more files and {parts} more parts are now in the folder. "
            f"Finish the task.{NOTE}"
        )
    return (
        "Nothing like that was found in the project. Finish what you can and say what is missing."
    )
