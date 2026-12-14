"""``mahlas doctor``: configuration checks and the ``--canary`` self-test (ARCHITECTURE §12, §13).

The canary test needs no network. It builds a synthetic repository full of canary
names, secrets and PII, plus this project's own sensitive terms, sends Claude
Code-shaped traffic through the real proxy app to an in-process mock upstream,
and checks that nothing sensitive left, that responses come back byte-exact and
that the leak guard blocks. Output names checks and term ids, never terms.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from mahlas.config import Config, ProxyConfig
from mahlas.core import aliasgen
from mahlas.core.detectors.pii import iban_valid, luhn_valid, tckn_valid
from mahlas.core.transform import UNKNOWN_SOURCE, Transformer
from mahlas.proxy.anthropic.sse import serialize
from mahlas.proxy.app import create_app


@dataclass
class Check:
    name: str
    status: str  # PASS | WARN | FAIL | INFO
    detail: str = ""


# ---------------------------------------------------------------- canary material


def _canary_word(rng: secrets.SystemRandom, used: set[str]) -> str:
    """A pseudo-word that cannot be an alias (aliases start with gjkpvz)."""
    while True:
        first = rng.choice("bcdfhlmnrstw")
        w = first.upper() + "".join(
            rng.choice("aeiou") + rng.choice("bcdfhlmnrstxw") for _ in range(4)
        )
        if w.lower() not in used and not any(c in aliasgen.ONSET_FIRST for c in w.lower()[1:]):
            used.add(w.lower())
            return w


def _valid_tckn(rng: secrets.SystemRandom) -> str:
    while True:
        d = [rng.randint(1, 9)] + [rng.randint(0, 9) for _ in range(8)]
        d.append(((d[0] + d[2] + d[4] + d[6] + d[8]) * 7 - (d[1] + d[3] + d[5] + d[7])) % 10)
        d.append(sum(d) % 10)
        s = "".join(map(str, d))
        if tckn_valid(s):
            return s


def _valid_card(rng: secrets.SystemRandom) -> str:
    while True:
        body = "4" + "".join(str(rng.randint(0, 9)) for _ in range(14))
        for c in "0123456789":
            if luhn_valid(body + c):
                n = body + c
                return " ".join(n[i : i + 4] for i in range(0, 16, 4))


def _valid_iban(rng: secrets.SystemRandom) -> str:
    bban = "".join(str(rng.randint(0, 9)) for _ in range(22))
    check = 98 - int("".join(str(int(c, 36)) for c in bban + "TR00")) % 97
    iban = f"TR{check:02d}{bban}"
    assert iban_valid(iban)
    return " ".join(iban[i : i + 4] for i in range(0, len(iban), 4))


@dataclass
class Canary:
    org: str
    product: str
    codename: str
    person: str
    secret_token: str
    password: str
    email: str
    ip: str
    tckn: str
    card: str
    iban: str
    phone: str

    def originals(self) -> list[str]:
        words = [self.org, self.product, self.codename, self.person]
        variants = [v for w in words for v in (w, w.upper(), w.lower())]
        return variants + [
            self.secret_token,
            self.password,
            self.email,
            self.ip,
            self.tckn,
            self.card,
            self.iban,
            self.phone,
        ]


def make_canary() -> Canary:
    rng = secrets.SystemRandom()
    used: set[str] = set()
    org, product, codename, person = (_canary_word(rng, used) for _ in range(4))
    a, b = rng.randint(10, 59), rng.randint(100, 999)
    cc, d = rng.randint(10, 99), rng.randint(10, 99)
    return Canary(
        org=org,
        product=product,
        codename=codename,
        person=person,
        secret_token="sk-ant-" + secrets.token_urlsafe(30).replace("-", "x").replace("_", "y"),
        password="Pw" + secrets.token_hex(6) + "!",
        email=f"{person.lower()}.{org.lower()}@{org.lower()}-corp.com",
        ip=f"10.{rng.randint(1, 250)}.{rng.randint(1, 250)}.{rng.randint(1, 250)}",
        tckn=_valid_tckn(rng),
        card=_valid_card(rng),
        iban=_valid_iban(rng),
        phone=f"+90 5{a} {b} {cc} {d}",
    )


def canary_files(c: Canary, own_terms: list[str]) -> dict[str, str]:
    own = "\n".join(f"// see {t}Client, {t.upper()}_FLAG and src/{t}/" for t in own_terms)
    return {
        f"src/{c.org}.{c.product}/{c.org}{c.product}Service.cs": (
            f"// Owner: {c.person} <{c.email}>, codename {c.codename}\n"
            f"namespace {c.org}.{c.product};\n"
            f"public class {c.org}{c.product}Service {{\n"
            f'    const string Token = "{c.secret_token}";\n'
            f'    const string {c.codename.upper()}_HOST = "{c.ip}";\n'
            f"    public decimal Rate() => 0.42m; // {c.codename.lower()} tuning\n"
            f"}}\n"
        ),
        "config/appsettings.json": json.dumps(
            {
                "ConnectionStrings": {"Main": f"Server=db;User Id=svc;Password={c.password};"},
                "Support": {"Phone": c.phone, "Iban": c.iban, "Card": c.card, "Tckn": c.tckn},
            },
            indent=2,
        )
        + "\n",
        "NOTES.md": f"Ask {c.person} before changing {c.product}.\n{own}\n",
    }


# ---------------------------------------------------------------- traffic


def _request(root: Path, files: dict[str, str], stream: bool) -> dict[str, Any]:
    msgs: list[dict[str, Any]] = [{"role": "user", "content": "Please review these files."}]
    for i, (name, text) in enumerate(files.items()):
        numbered = "".join(f"{n + 1:>6}\t{line}" for n, line in enumerate(text.splitlines(True)))
        msgs.append(
            {
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "plan", "signature": "c2ln"},
                    {
                        "type": "tool_use",
                        "id": f"t{i}",
                        "name": "Read",
                        "input": {"file_path": str(root / name)},
                    },
                ],
            }
        )
        msgs.append(
            {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": f"t{i}", "content": numbered}],
            }
        )
    return {
        "model": "canary",
        "max_tokens": 100,
        "stream": stream,
        "system": [{"type": "text", "text": f"Working directory: {root}"}],
        "messages": msgs,
    }


async def run_canary(cfg: Config, project_terms: list[str]) -> list[Check]:
    """Run the self-test in a throwaway state directory."""
    from mahlas.engine import build_pipeline

    checks: list[Check] = []
    c = make_canary()
    tmp = Path(tempfile.mkdtemp(prefix="mahlas-canary-"))
    try:
        (tmp / ".mahlas").mkdir()
        user_terms = [
            {"term": c.org, "category": "org"},
            {"term": c.product, "category": "product"},
            {"term": c.codename, "category": "codename"},
            {"term": c.person, "category": "person"},
        ] + [{"term": t, "category": "other"} for t in project_terms]
        (tmp / ".mahlas" / "terms.yaml").write_text(
            json.dumps({"sensitive": user_terms}), encoding="utf-8"
        )
        files = canary_files(c, project_terms)
        for name, text in files.items():
            (tmp / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp / name).write_text(text, encoding="utf-8")
        pipe = build_pipeline(tmp, cfg)
        pipe.worker = None  # never call a model from the self-test
        t = pipe.t
        seen: list[bytes] = []
        target = f"src/{c.org}.{c.product}/{c.org}{c.product}Service.cs"
        real = files[target]
        view = t.forward(real)
        old_seen = next(line for line in view.splitlines() if "Rate()" in line)
        edit = {
            "file_path": t.forward(str(tmp / target)),
            "old_string": old_seen,
            "new_string": old_seen.replace("0.42m", "0.43m"),
        }
        reply_text = t.forward(f"{c.org} {c.codename} looks fine; {c.person} owns it.")

        def upstream(request: httpx.Request) -> httpx.Response:
            seen.append(request.content)
            body = json.loads(request.content)
            if body.get("stream"):
                return httpx.Response(
                    200,
                    content=_sse(reply_text, edit),
                    headers={"content-type": "text/event-stream"},
                )
            return httpx.Response(
                200,
                json={
                    "type": "message",
                    "content": [
                        {"type": "thinking", "thinking": "plan", "signature": "c2ln"},
                        {"type": "text", "text": reply_text},
                        {"type": "tool_use", "id": "e", "name": "Edit", "input": edit},
                    ],
                },
            )

        mock = httpx.AsyncClient(transport=httpx.MockTransport(upstream), base_url="http://up")
        app = create_app(ProxyConfig(upstream="http://up"), pipeline=pipe, client=mock)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://proxy"
        ) as client:
            r1 = await client.post("/v1/messages", json=_request(tmp, files, stream=False))
            r2 = await client.post("/v1/messages", json=_request(tmp, files, stream=True))
            leaky = _request(tmp, files, stream=False)
            leaky["messages"][1]["content"][1]["input"] = {f"{c.org}Override": True}
            r3 = await client.post("/v1/messages", json=leaky)

        egress = b"".join(seen[:2]).decode("utf-8", "replace")
        leaked = [o for o in c.originals() if o in egress]
        checks.append(
            Check(
                "canary: no synthetic name, secret or PII left the machine",
                "FAIL" if leaked else "PASS",
                f"{len(leaked)} of {len(c.originals())} canaries found in egress",
            )
        )
        own_hits = sorted({h for s in _strings(egress) for h in t.leaks(s)})
        checks.append(
            Check(
                "canary: this project's sensitive terms did not leave",
                "FAIL" if own_hits else "PASS",
                f"{len(project_terms)} project terms checked"
                + (f"; hits: {', '.join(own_hits[:5])}" if own_hits else ""),
            )
        )

        ok_text = ok_edit = ok_think = False
        if r1.status_code == 200:
            out = r1.json()
            ok_think = out["content"][0] == {
                "type": "thinking",
                "thinking": "plan",
                "signature": "c2ln",
            }
            ok_text = (
                out["content"][1]["text"] == f"{c.org} {c.codename} looks fine; {c.person} owns it."
            )
            e = out["content"][2]["input"]
            ok_edit = e["file_path"] == str(tmp / target) and real.count(e["old_string"]) == 1
        checks.append(
            Check("non-stream response reversed byte-exact", "PASS" if ok_text else "FAIL")
        )
        checks.append(
            Check(
                "Edit.old_string matches the real file exactly once", "PASS" if ok_edit else "FAIL"
            )
        )
        checks.append(Check("thinking blocks untouched", "PASS" if ok_think else "FAIL"))

        text, partial = _assemble(r2.content.decode("utf-8")) if r2.status_code == 200 else ("", "")
        ok_stream = text == f"{c.org} {c.codename} looks fine; {c.person} owns it."
        try:
            ok_stream = ok_stream and real.count(json.loads(partial)["old_string"]) == 1
        except (ValueError, KeyError):
            ok_stream = False
        checks.append(
            Check(
                "streamed response reversed (text and tool JSON)", "PASS" if ok_stream else "FAIL"
            )
        )
        blocked = r3.status_code == 400 and len(seen) == 2 and c.org not in r3.text
        checks.append(
            Check(
                "leak guard blocks a sensitive JSON key, without naming it",
                "PASS" if blocked else "FAIL",
            )
        )
        if pipe.vault:
            pipe.vault.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return checks


def _strings(blob: str) -> list[str]:
    out: list[str] = []
    for line in blob.splitlines():
        try:
            data = json.loads(line)
        except ValueError:
            out.append(line)
            continue
        from mahlas.proxy.anthropic.walk import egress_strings

        out += list(egress_strings(data))
    return out


def _sse(text: str, edit: dict[str, str]) -> bytes:
    tool = json.dumps(edit, ensure_ascii=False)
    ev = [
        serialize("message_start", {"type": "message_start", "message": {"id": "m"}}),
        serialize(
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
        ),
    ]
    for i in range(0, len(text), 3):
        ev.append(
            serialize(
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": text[i : i + 3]},
                },
            )
        )
    ev.append(serialize("content_block_stop", {"type": "content_block_stop", "index": 0}))
    ev.append(
        serialize(
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "tool_use", "id": "e", "name": "Edit", "input": {}},
            },
        )
    )
    for i in range(0, len(tool), 5):
        ev.append(
            serialize(
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": 1,
                    "delta": {"type": "input_json_delta", "partial_json": tool[i : i + 5]},
                },
            )
        )
    ev.append(serialize("content_block_stop", {"type": "content_block_stop", "index": 1}))
    ev.append(serialize("message_stop", {"type": "message_stop"}))
    return b"".join(ev)


def _assemble(sse: str) -> tuple[str, str]:
    text, partial = [], []
    for block in sse.split("\n\n"):
        for line in block.splitlines():
            if line.startswith("data: "):
                d = json.loads(line[6:])
                if d.get("type") == "content_block_delta":
                    if d["delta"]["type"] == "text_delta":
                        text.append(d["delta"]["text"])
                    elif d["delta"]["type"] == "input_json_delta":
                        partial.append(d["delta"]["partial_json"])
    return "".join(text), "".join(partial)


# ---------------------------------------------------------------- configuration checks


def project_sensitive_terms(t: Transformer, limit: int = 300) -> list[str]:
    """Policy terms (user, scan, llm) usable as extra canaries: those long enough to
    stand alone in an identifier."""
    terms = [n for n, i in t.terms.items() if i.source != UNKNOWN_SOURCE and n.isalpha()]
    return sorted(terms)[:limit]


def config_checks(
    root: Path, cfg: Config, *, reach: Callable[[str], bool] | None = None
) -> list[Check]:
    from mahlas.discovery.gitmeta import _git
    from mahlas.llm.backend import LLMError, check_local
    from mahlas.vault.store import Vault
    from mahlas.vault.termsfile import TermsFile
    from mahlas.wrapper import find_claude, scan_staleness

    out: list[Check] = []
    state = root / ".mahlas"
    if not state.exists():
        out.append(Check(".mahlas/ exists", "WARN", "run `mahlas init`"))
        return out
    try:
        tf = TermsFile.load(state / "terms.yaml")
        out.append(
            Check(
                "terms.yaml valid",
                "PASS",
                f"{len(tf.sensitive)} sensitive, {len(tf.safe)} safe, {len(tf.patterns)} patterns",
            )
        )
    except Exception as e:  # pydantic / yaml errors
        out.append(Check("terms.yaml valid", "FAIL", type(e).__name__))
    tracked = _git(root, "ls-files", "--", ".mahlas/vault.db", ".mahlas/audit")
    if tracked:
        out.append(
            Check(
                "vault and audit are not committed",
                "FAIL",
                "git tracks .mahlas/vault.db or .mahlas/audit: remove them from git",
            )
        )
    else:
        out.append(Check("vault and audit are not committed", "PASS"))
    if (state / "vault.db").exists():
        v = Vault(state / "vault.db")
        st = scan_staleness(root, v)
        v.close()
        if st.never_scanned:
            out.append(Check("scan is fresh", "WARN", "never scanned: run `mahlas scan`"))
        elif st.changed_files:
            out.append(
                Check(
                    "scan is fresh",
                    "WARN",
                    f"{st.changed_files} file(s) changed since: `mahlas scan --changed`",
                )
            )
        else:
            out.append(Check("scan is fresh", "PASS"))
    else:
        out.append(Check("scan is fresh", "WARN", "never scanned: run `mahlas scan`"))
    out.append(Check("policy", "INFO", f"mode {cfg.policy.mode}, media {cfg.proxy.media_policy}"))
    if cfg.llm.backend == "null":
        out.append(Check("local model", "INFO", "none (rules only)"))
    else:
        try:
            check_local(cfg.llm.base_url, cfg.llm.allow_remote)
            ok = (reach or _reachable)(cfg.llm.base_url)
            out.append(
                Check(
                    "local model reachable",
                    "PASS" if ok else "WARN",
                    f"{cfg.llm.backend} {cfg.llm.model} at {cfg.llm.base_url}",
                )
            )
        except LLMError as e:
            out.append(Check("local model is local", "FAIL", str(e)))
    exe = find_claude()
    out.append(Check("claude on PATH", "PASS" if exe else "WARN", exe or "not found"))
    return out


def _reachable(base_url: str) -> bool:
    url = base_url.rstrip("/")
    paths = ["/models"] if url.endswith("/v1") else ["/api/tags", "/v1/models"]
    for p in paths:
        try:
            if httpx.get(url + p, timeout=3).status_code < 500:
                return True
        except httpx.HTTPError:
            continue
    return False


def canary(cfg: Config, project_terms: list[str]) -> list[Check]:
    return asyncio.run(run_canary(cfg, project_terms))
