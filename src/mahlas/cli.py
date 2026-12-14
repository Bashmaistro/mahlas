import typer

app = typer.Typer(help="mahlas: local pseudonymization proxy", no_args_is_help=True)


@app.command()
def version() -> None:
    """Print the version."""
    from mahlas import __version__

    typer.echo(__version__)


@app.callback()
def main() -> None:
    """mahlas: local pseudonymization proxy."""
