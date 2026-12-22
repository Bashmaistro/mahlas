"""Command-line interface (ARCHITECTURE §10, §12)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer

if TYPE_CHECKING:
    from starlette.applications import Starlette

    from mahlas.config import Config, ProxyConfig
    from mahlas.discovery.llm_pass import LLMPassReport
    from mahlas.llm.backend import LLMBackend
    from mahlas.llm.evaluate import EvalReport

app = typer.Typer(help="mahlas: local pseudonymization proxy", no_args_is_help=True)

DEFAULT_SERVE_PORT = 8787


def _version(value: bool) -> None:
    if value:
        from mahlas import __version__

        typer.echo(__version__)
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool | None,
        typer.Option("--version", callback=_version, is_eager=True, help="Print the version."),
    ] = None,
) -> None:
    """mahlas: local pseudonymization proxy."""


@app.command()
def version() -> None:
    """Print the version."""
    from mahlas import __version__

    typer.echo(__version__)


TERMS_TEMPLATE = """\
# mahlas policy: commit this file so the team shares it.
sensitive:
  - term: Globex          # your company / client / product / codename
    category: org         # org | person | product | codename | domain | location | other
  # - term: globex-internal.net
  #   category: domain
  # - term: Ali
  #   category: person
  #   match: boundary     # substring | boundary
safe: []                  # never anonymize these
patterns: []              # extra secret regexes, e.g. {name: ticket, regex: 'PRJ-\\d{4,}'}
"""


@app.command()
def init() -> None:
    """Create .mahlas/ with a terms.yaml template in the current directory."""
    from mahlas.engine import state_dir

    path = state_dir(Path.cwd()) / "terms.yaml"
    if path.exists():
        typer.echo(f"{path} already exists")
        raise typer.Exit(0)
    path.write_text(TERMS_TEMPLATE, encoding="utf-8")
    typer.echo(f"created {path}: list your sensitive terms there")


def _llm_backend(cfg: Config, backend: str | None, model: str | None, base_url: str | None,
                 allow_remote: bool) -> LLMBackend:  # fmt: skip
    """Build the configured backend, with CLI overrides. Exits with a message on error."""
    import os

    from mahlas.llm.backend import LLMError, make_backend

    c = cfg.llm
    key = os.environ.get(c.api_key_env) if c.api_key_env else None
    try:
        return make_backend(
            backend or c.backend,
            base_url or c.base_url,
            model or c.model,
            allow_remote=allow_remote or c.allow_remote,
            api_key=key,
            timeout=c.timeout_s,
        )
    except LLMError as e:
        typer.secho(f"error: {e}", fg="red", err=True)
        raise typer.Exit(2) from e


BackendOpt = Annotated[
    str | None, typer.Option("--backend", help="openai_compat | ollama | null (default: config).")
]
ModelOpt = Annotated[str | None, typer.Option("--model", help="Local model name.")]
BaseUrlOpt = Annotated[str | None, typer.Option("--base-url", help="Local model server URL.")]
RemoteOpt = Annotated[
    bool, typer.Option("--allow-remote-llm", help="Allow a classifier on a public address.")
]


@app.command()
def scan(
    changed: Annotated[
        bool, typer.Option("--changed", help="Only files changed since HEAD (git diff).")
    ] = False,
    llm: Annotated[
        bool | None,
        typer.Option("--llm/--no-llm", help="Refine UNKNOWN terms with the local model."),
    ] = None,
    backend: BackendOpt = None,
    model: ModelOpt = None,
    base_url: BaseUrlOpt = None,
    allow_remote_llm: RemoteOpt = False,
    config: Annotated[Path, typer.Option(help="Path to mahlas.toml.")] = Path("mahlas.toml"),
    top: Annotated[int, typer.Option(help="How many UNKNOWN terms to list.")] = 25,
) -> None:
    """Discover candidate terms in this repository (no LLM)."""
    from mahlas.config import Config
    from mahlas.discovery.scanner import Scanner
    from mahlas.discovery.vocabulary import get_vocabulary
    from mahlas.engine import state_dir
    from mahlas.vault.store import Vault

    cfg = Config.load(config)
    root = Path.cwd()
    vault = Vault(state_dir(root) / "vault.db")
    vocab = get_vocabulary(cfg.vocab.en_zipf, cfg.vocab.tr_zipf)
    from mahlas.vault.termsfile import TermsFile

    scanner = Scanner(
        root,
        vault,
        vocab,
        min_term_len=cfg.policy.min_term_len,
        exclude=cfg.scan.exclude,
        user=TermsFile.load(root / ".mahlas" / "terms.yaml"),
        review_below_zipf=cfg.llm.review_below_zipf,
    )
    r = scanner.run(changed_only=changed)
    use_llm = llm if llm is not None else (backend or cfg.llm.backend) != "null"
    if use_llm:
        import asyncio

        from mahlas.discovery.llm_pass import refine
        from mahlas.llm.classifier import Classifier

        b = _llm_backend(cfg, backend, model, base_url, allow_remote_llm)
        clf = Classifier(
            b,
            batch_size=cfg.llm.batch_size,
            concurrency=cfg.llm.concurrency,
            max_contexts=cfg.llm.max_contexts,
        )

        async def _run() -> LLMPassReport:
            try:
                return await refine(
                    scanner, r, clf, threshold=cfg.llm.confidence_threshold, doc_paths=r.paths
                )
            finally:
                await b.aclose()

        lr = asyncio.run(_run())
        typer.echo(
            f"llm {b.model}: {lr.classified} classified, {lr.cached} cached, "
            f"{lr.to_sensitive} -> sensitive, {lr.to_safe} -> safe, {lr.ner_terms} names from "
            f"free text, {lr.suspects} compound names, {lr.failed_batches} failed batches"
        )
        r.decisions.sort(key=lambda d: (-d.count, d.norm))
    vault.close()
    typer.echo(
        f"scanned {r.files_scanned} files, {r.files_unchanged} unchanged, "
        f"{r.files_skipped} skipped, {r.files_removed} removed in {r.seconds:.1f}s"
    )
    sens, unknown, safe = r.by("sensitive"), r.by("unknown"), r.by("safe")
    typer.echo(f"\nSENSITIVE ({len(sens)}): pseudonymized")
    for d in sens[:top]:
        typer.echo(f"  {d.surface:<28} {d.category:<8} {d.source:<10} x{d.count}")
    typer.echo(f"\nUNKNOWN ({len(unknown)}): pseudonymized in strict mode until reviewed")
    for d in unknown[:top]:
        typer.echo(f"  {d.surface:<28} x{d.count}")
    weak = [d for d in safe if d.source == "vocab-weak"]
    typer.echo(f"\nSAFE (manifests, terms.yaml, rare words): {len(safe)}")
    if weak and not use_llm:
        typer.echo(
            f"  {len(weak)} rare words (place names, surnames, words used as codenames) are SAFE;\n"
            "  a local model (`--llm`) would review them. Mark real ones in terms.yaml."
        )
    typer.echo("\nNext: `mahlas review` to confirm decisions into .mahlas/terms.yaml")


CATEGORY_KEYS = {"o": "org", "p": "person", "r": "product", "c": "codename", "d": "domain",
                 "l": "location", "x": "other"}  # fmt: skip
CATEGORY_PROMPT = "  category [o]rg [p]erson p[r]oduct [c]odename [d]omain [l]ocation [x]other"


@app.command()
def review(
    sensitive: Annotated[
        list[str] | None, typer.Option("--sensitive", help="Mark TERM sensitive (repeatable).")
    ] = None,
    safe: Annotated[
        list[str] | None, typer.Option("--safe", help="Mark TERM safe (repeatable).")
    ] = None,
    category: Annotated[str, typer.Option(help="Category for --sensitive terms.")] = "other",
    show_all: Annotated[
        bool, typer.Option("--all", help="Also confirm scan-SENSITIVE terms, not only UNKNOWN.")
    ] = False,
    list_only: Annotated[bool, typer.Option("--list", help="Print, do not ask.")] = False,
    limit: Annotated[int, typer.Option(help="Most terms to go through.")] = 200,
) -> None:
    """Confirm scan results into .mahlas/terms.yaml (user decisions always win)."""
    from mahlas.engine import state_dir
    from mahlas.vault.store import Vault
    from mahlas.vault.termsfile import TermsFile

    d = state_dir(Path.cwd())
    terms_path = d / "terms.yaml"
    tf = TermsFile.load(terms_path)
    vault = Vault(d / "vault.db")
    changed = 0

    def decide(term: str, decision: str, cat: str) -> None:
        nonlocal changed
        from mahlas.core.casing import fold

        tf.decide(term, decision, cat)  # type: ignore[arg-type]
        vault.set_decision(fold(term), decision, cat, "user")
        changed += 1

    if sensitive or safe:
        for term in sensitive or []:
            decide(term, "sensitive", category)
        for term in safe or []:
            decide(term, "safe", "generic")
    else:
        rows = [
            r
            for r in vault.terms()
            if r[2] == "unknown" or (show_all and r[2] == "sensitive" and r[4] != "user")
        ]
        if not rows:
            typer.echo("nothing to review. Run `mahlas scan` first.")
        for norm, surface, decision, cat, source, count in rows[:limit]:
            typer.echo(f"\n{surface}  ({decision}, {source}, x{count})")
            for path, line, snippet in vault.contexts(norm):
                typer.echo(f"    {path}:{line}: {snippet}")
            if list_only:
                continue
            answer = (
                typer.prompt(
                    "  [s]ensitive / [a] safe / [n]ext / [q]uit", default="n", show_default=False
                )
                .strip()
                .lower()
            )
            if answer.startswith("q"):
                break
            if answer.startswith("a"):
                decide(surface, "safe", "generic")
            elif answer.startswith("s"):
                current = next((k for k, v in CATEGORY_KEYS.items() if v == cat), "x")
                key = typer.prompt(CATEGORY_PROMPT, default=current).strip().lower()[:1]
                decide(surface, "sensitive", CATEGORY_KEYS.get(key, "other"))
    if changed:
        tf.save(terms_path)
        typer.echo(f"\n{changed} decision(s) written to {terms_path}")
    vault.close()


@app.command(name="eval")
def eval_cmd(
    backend: BackendOpt = None,
    model: ModelOpt = None,
    base_url: BaseUrlOpt = None,
    allow_remote_llm: RemoteOpt = False,
    dataset: Annotated[Path, typer.Option(help="Labeled terms.")] = Path("evals/terms.yaml"),
    threshold: Annotated[float | None, typer.Option(help="Confidence threshold.")] = None,
    write: Annotated[
        bool, typer.Option("--write", help="Append a row to docs/model-results.md.")
    ] = False,
    results: Annotated[Path, typer.Option(help="Results file.")] = Path("docs/model-results.md"),
    config: Annotated[Path, typer.Option(help="Path to mahlas.toml.")] = Path("mahlas.toml"),
) -> None:
    """Measure classification quality: rules only (null backend) or with a local model."""
    import asyncio

    from mahlas.config import Config
    from mahlas.discovery.vocabulary import get_vocabulary
    from mahlas.llm.classifier import Classifier
    from mahlas.llm.evaluate import append_results, evaluate, load_items

    cfg = Config.load(config)
    items = load_items(dataset)
    b = _llm_backend(cfg, backend, model, base_url, allow_remote_llm)
    clf = (
        None
        if b.name == "null"
        else Classifier(b, batch_size=cfg.llm.batch_size, concurrency=cfg.llm.concurrency)
    )
    thr = threshold if threshold is not None else cfg.llm.confidence_threshold

    async def _run() -> EvalReport:
        try:
            return await evaluate(
                items, get_vocabulary(cfg.vocab.en_zipf, cfg.vocab.tr_zipf), clf,
                threshold=thr, review_below_zipf=cfg.llm.review_below_zipf,
                backend=b.name, model=b.model,
            )  # fmt: skip
        finally:
            await b.aclose()

    r = asyncio.run(_run())
    acc = r.model_accuracy()
    typer.echo(f"{r.backend}/{r.model} on {len(r.outcomes)} terms (threshold {thr}):")
    typer.echo(
        f"  recall    {r.recall():6.1%}   (TR {r.recall('tr'):.1%}, EN {r.recall('en'):.1%})"
    )
    typer.echo(
        f"  readable  {r.readable():6.1%}   (TR {r.readable('tr'):.1%}, EN {r.readable('en'):.1%})"
    )
    typer.echo(f"  precision {r.precision():6.1%}   unknown {r.unknown_rate():.1%}")
    typer.echo(f"  model accuracy on routed terms: {'-' if acc is None else f'{acc:.1%}'}")
    leaks = r.leaks()
    typer.echo(
        f"  leaks: {len(leaks)}" + (": " + ", ".join(o.item.term for o in leaks) if leaks else "")
    )
    if r.reviewable_leaks:
        typer.echo(f"  {r.reviewable_leaks} of them are rare words a local model would review")
    if write:
        append_results(results, r)
        typer.echo(f"row appended to {results}")


def build_app(root: Path, cfg: Config, proxy_cfg: ProxyConfig, *, record: Path | None = None,
              passthrough: bool = False) -> tuple[Starlette, list[str], str | None]:  # fmt: skip
    """The proxy app for ``root``, notes about how it is set up, and the dashboard token."""
    from mahlas.proxy.app import create_app
    from mahlas.proxy.recorder import Recorder

    notes: list[str] = []
    pipeline = None
    if not passthrough:
        from mahlas.engine import build_pipeline

        pipeline = build_pipeline(root, cfg)
        t = pipeline.t
        mode = "strict: unknown words are pseudonymized" if t.strict else "balanced"
        notes.append(f"{len(t.terms)} sensitive terms (scan + terms.yaml), policy {mode}")
    recorder = Recorder(record) if record else None
    if record:
        notes.append(f"recording raw traffic to {record}/ (synthetic repos only!)")
    background = []
    if pipeline is not None and pipeline.worker is not None:
        background.append(pipeline.worker.run)
        notes.append(f"background classifier: {pipeline.worker.model_key} (local only)")
    dashboard = None
    if pipeline is not None:
        import secrets

        from mahlas.proxy.dashboard import Dashboard

        dashboard = Dashboard(
            pipeline.t, root / ".mahlas" / "audit", secrets.token_urlsafe(18), mode=cfg.policy.mode
        )
    application = create_app(
        proxy_cfg, pipeline=pipeline, recorder=recorder, background=background, dashboard=dashboard
    )
    return application, notes, dashboard.token if dashboard else None


@app.command(
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
def claude(
    ctx: typer.Context,
    claude_bin: Annotated[
        str | None, typer.Option("--claude-bin", help="claude executable (default: on PATH).")
    ] = None,
    scan_first: Annotated[
        bool | None,
        typer.Option(
            "--mahlas-scan/--mahlas-no-scan",
            help="Run `mahlas scan --changed` first when the scan is stale (default: ask).",
        ),
    ] = None,
    config: Annotated[
        Path | None, typer.Option("--mahlas-config", help="Path to mahlas.toml.")
    ] = None,
) -> None:
    """Run Claude Code through mahlas. Other arguments go to `claude` unchanged."""
    import sys

    from mahlas.config import Config
    from mahlas.engine import state_dir
    from mahlas.proxy.server import ProxyServer
    from mahlas.vault.store import Vault
    from mahlas.wrapper import find_claude, project_root, run_child, scan_age, scan_staleness

    root = project_root(Path.cwd())
    cfg = Config.load(config or root / "mahlas.toml")
    exe = find_claude(claude_bin)
    if exe is None:
        typer.secho("error: `claude` not found on PATH (or set --claude-bin)", fg="red", err=True)
        raise typer.Exit(127)

    vault = Vault(state_dir(root) / "vault.db")
    stale = scan_staleness(root, vault)
    age = scan_age(vault)
    vault.close()
    if stale.stale:
        what = "never scanned" if stale.never_scanned else f"{stale.changed_files} file(s) changed"
        msg = f"mahlas: scan is stale ({what}; last scan {age})."
        do_scan = scan_first
        if do_scan is None and sys.stdin.isatty():
            do_scan = typer.confirm(msg + " Scan now?", default=True, err=True)
        elif do_scan is None:
            typer.secho(msg + " Run `mahlas scan`.", fg="yellow", err=True)
        if do_scan:
            from mahlas.discovery.scanner import Scanner
            from mahlas.discovery.vocabulary import get_vocabulary
            from mahlas.vault.termsfile import TermsFile

            v = Vault(state_dir(root) / "vault.db")
            Scanner(
                root, v, get_vocabulary(cfg.vocab.en_zipf, cfg.vocab.tr_zipf),
                min_term_len=cfg.policy.min_term_len, exclude=cfg.scan.exclude,
                user=TermsFile.load(root / ".mahlas" / "terms.yaml"),
                review_below_zipf=cfg.llm.review_below_zipf,
            ).run(changed_only=not stale.never_scanned)  # fmt: skip
            v.close()

    proxy_cfg = cfg.proxy.model_copy(update={"host": "127.0.0.1"})
    application, notes, token = build_app(root, cfg, proxy_cfg)
    with ProxyServer(application) as server:
        typer.secho(f"mahlas: {server.url} -> {proxy_cfg.upstream}", fg="green", err=True)
        if token:
            notes.append(f"dashboard: {server.url}/_mahlas/?token={token}")
        for note in notes:
            typer.secho(f"  {note}", err=True)
        from mahlas.wrapper import child_env

        code = run_child([exe, *ctx.args], child_env(server.url))
    raise typer.Exit(code)


@app.command()
def ui(
    project: Annotated[
        Path | None, typer.Argument(help="Project folder (default: the current folder).")
    ] = None,
    claude_bin: Annotated[
        str | None, typer.Option("--claude-bin", help="claude executable (default: on PATH).")
    ] = None,
) -> None:
    """Open the desktop window: Claude Code with mahlas, a file area and local models."""
    from mahlas.ui.desktop import too_broad
    from mahlas.ui.webapp import run
    from mahlas.wrapper import find_claude, project_root

    root = project_root((project or Path.cwd()).resolve())
    if too_broad(root):
        typer.secho(
            f"error: {root} is not a project folder (the home folder or above). The window reads "
            "the whole folder; open a project: mahlas ui path/to/project",
            fg="red",
            err=True,
        )
        raise typer.Exit(2)
    run(root, find_claude(claude_bin))


@app.command()
def inspect(
    which: Annotated[str, typer.Argument(help="`last`, `list` or a request id.")] = "last",
    diff: Annotated[bool, typer.Option("--diff", help="Show changed lines.")] = False,
    max_lines: Annotated[int, typer.Option(help="Most changed lines to show.")] = 200,
    config: Annotated[Path, typer.Option(help="Path to mahlas.toml.")] = Path("mahlas.toml"),
) -> None:
    """Show what a request sent, next to what it was locally."""
    from mahlas.audit.inspect import find, inspect_payload
    from mahlas.audit.log import AuditLog
    from mahlas.config import Config
    from mahlas.engine import STATE_DIR, build_transformer
    from mahlas.wrapper import project_root

    root = project_root(Path.cwd())
    cfg = Config.load(config if config.exists() else root / "mahlas.toml")
    kept = AuditLog(root / STATE_DIR / "audit").kept()
    if which == "list":
        for p in reversed(kept):
            meta = json.loads(p.read_text(encoding="utf-8")).get("meta", {})
            typer.echo(
                f"{meta.get('id')}  {meta.get('route'):<12} {meta.get('model') or '-':<28} "
                f"{meta.get('bytes_out', 0):>9} B  {meta.get('replacements')}"
            )
        return
    path = find(kept, which)
    if path is None:
        typer.secho(
            "no kept request found. Requests are kept after they pass through the proxy "
            "([audit] keep_last).",
            fg="yellow",
        )
        raise typer.Exit(1)
    t, vault = build_transformer(root, cfg)
    ins = inspect_payload(path, t)
    vault.close()
    m = ins.meta
    typer.echo(f"request {m.get('id')}  route {m.get('route')}  model {m.get('model')}")
    typer.echo(
        f"  {m.get('bytes_in')} B local -> {m.get('bytes_out')} B sent, "
        f"leak guard {m.get('leak_guard')}, {ins.strings} strings"
    )
    typer.echo(f"\nreplacements ({len(ins.replacements)} distinct):")
    for r in ins.replacements:
        typer.echo(f"  {r.local:<32} -> {r.sent:<32} {r.kind:<6} x{r.count}")
    if diff:
        typer.echo(f"\nchanged lines ({len(ins.changes)}):")
        for c in ins.changes[:max_lines]:
            typer.echo(f"  {c.path}:{c.line}")
            typer.secho(f"    local: {c.local}", fg="red")
            typer.secho(f"    sent:  {c.sent}", fg="green")
        if len(ins.changes) > max_lines:
            typer.echo(f"  ... {len(ins.changes) - max_lines} more (--max-lines)")


@app.command()
def doctor(
    canary: Annotated[
        bool, typer.Option("--canary", help="Self-test with synthetic canaries (no network).")
    ] = False,
    config: Annotated[Path, typer.Option(help="Path to mahlas.toml.")] = Path("mahlas.toml"),
) -> None:
    """Check configuration; with --canary, prove nothing sensitive leaves."""
    from mahlas import doctor as doc
    from mahlas.config import Config
    from mahlas.wrapper import project_root

    root = project_root(Path.cwd())
    cfg = Config.load(config if config.exists() else root / "mahlas.toml")
    checks = doc.config_checks(root, cfg)
    if canary:
        from mahlas.engine import build_transformer

        terms: list[str] = []
        if (root / ".mahlas").exists():
            t, vault = build_transformer(root, cfg)
            terms = doc.project_sensitive_terms(t)
            vault.close()
        checks += doc.canary(cfg, terms)
    colors = {"PASS": "green", "WARN": "yellow", "FAIL": "red", "INFO": "blue"}
    for c in checks:
        typer.secho(f"  {c.status:<4}", fg=colors[c.status], nl=False)
        typer.echo(f"  {c.name}" + (f": {c.detail}" if c.detail else ""))
    if any(c.status == "FAIL" for c in checks):
        raise typer.Exit(1)


@app.command()
def serve(
    host: Annotated[
        str | None, typer.Option(help="Bind address (loopback only by default).")
    ] = None,
    port: Annotated[int | None, typer.Option(help="Port (default 8787).")] = None,
    upstream: Annotated[str | None, typer.Option(help="Upstream API base URL.")] = None,
    config: Annotated[Path, typer.Option(help="Path to mahlas.toml.")] = Path("mahlas.toml"),
    record: Annotated[
        Path | None,
        typer.Option(
            "--record",
            help="Write request/response fixtures to this directory. Raw bodies are stored: "
            "use synthetic repositories only.",
        ),
    ] = None,
    passthrough: Annotated[
        bool,
        typer.Option("--passthrough", help="Forward unchanged (no pseudonymization)."),
    ] = False,
) -> None:
    """Run the proxy. Point a client at it with ANTHROPIC_BASE_URL."""
    import uvicorn

    from mahlas.config import Config

    cfg = Config.load(config)
    proxy_cfg = cfg.proxy.model_copy(
        update={k: v for k, v in {"host": host, "upstream": upstream}.items() if v is not None}
    )
    bind_port = port or proxy_cfg.port or DEFAULT_SERVE_PORT
    if proxy_cfg.host not in {"127.0.0.1", "::1", "localhost"}:
        typer.secho(f"warning: binding to non-loopback address {proxy_cfg.host}", fg="yellow")
    application, notes, token = build_app(
        Path.cwd(), cfg, proxy_cfg, record=record, passthrough=passthrough
    )
    if token:
        notes.append(f"dashboard: http://{proxy_cfg.host}:{bind_port}/_mahlas/?token={token}")
    mode = "passthrough" if passthrough else "pseudonymizing"
    typer.echo(f"mahlas ({mode}) on http://{proxy_cfg.host}:{bind_port} -> {proxy_cfg.upstream}")
    typer.echo(f"  export ANTHROPIC_BASE_URL=http://{proxy_cfg.host}:{bind_port}")
    typer.echo(
        f"  export OPENAI_BASE_URL=http://{proxy_cfg.host}:{bind_port}/v1"
        f"   # OpenAI-compatible clients -> {proxy_cfg.openai_upstream}"
    )
    for note in notes:
        typer.echo(f"  {note}")
    uvicorn.run(application, host=proxy_cfg.host, port=bind_port, log_level="warning")
