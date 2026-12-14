"""Command-line interface (ARCHITECTURE §10, §12)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

app = typer.Typer(help="mahlas: local pseudonymization proxy", no_args_is_help=True)

DEFAULT_SERVE_PORT = 8787


@app.callback()
def main() -> None:
    """mahlas: local pseudonymization proxy."""


@app.command()
def version() -> None:
    """Print the version."""
    from mahlas import __version__

    typer.echo(__version__)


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
        bool, typer.Option("--passthrough", help="M0 mode: forward everything unchanged.")
    ] = False,
) -> None:
    """Run the proxy. Point a client at it with ANTHROPIC_BASE_URL."""
    import uvicorn

    from mahlas.config import Config
    from mahlas.proxy.app import create_app
    from mahlas.proxy.recorder import Recorder

    cfg = Config.load(config)
    proxy_cfg = cfg.proxy.model_copy(
        update={k: v for k, v in {"host": host, "upstream": upstream}.items() if v is not None}
    )
    bind_port = port or proxy_cfg.port or DEFAULT_SERVE_PORT
    if proxy_cfg.host not in {"127.0.0.1", "::1", "localhost"}:
        typer.secho(f"warning: binding to non-loopback address {proxy_cfg.host}", fg="yellow")

    pipeline = None
    if not passthrough:
        # M0: the pseudonymizing pipeline arrives in M1.
        passthrough = True

    recorder = Recorder(record) if record else None
    application = create_app(proxy_cfg, pipeline=pipeline, recorder=recorder)
    mode = "passthrough" if passthrough else "pseudonymizing"
    typer.echo(f"mahlas ({mode}) on http://{proxy_cfg.host}:{bind_port} -> {proxy_cfg.upstream}")
    typer.echo(f"  export ANTHROPIC_BASE_URL=http://{proxy_cfg.host}:{bind_port}")
    if recorder:
        typer.secho(f"  recording raw traffic to {record}/ (synthetic repos only!)", fg="yellow")
    uvicorn.run(application, host=proxy_cfg.host, port=bind_port, log_level="warning")
