import typer
from rich.console import Console

from app.db import GetDB
from app.subscription import happ

app = typer.Typer(no_args_is_help=True, help="Happ: Provider ID and directive lines of the subscriptions.")
console = Console()


@app.command(name="show")
def show():
    """Show the Provider ID in force (and where it comes from) and the lines subscriptions start with."""
    with GetDB() as db:
        st = happ.load(db)
    eff = happ.effective(st)
    console.print(f"Happ: [bold]{'active' if eff['active'] else 'not active'}[/]")
    console.print(f"Provider ID: {eff['provider_id'] or '-'}  (source: {eff['source']})")
    for line in (["#providerid " + eff["provider_id"]] if eff["provider_id"] else []) + list(eff["directives"]):
        console.print("  " + line, markup=False)


@app.command(name="id")
def set_id(provider_id: str = typer.Argument(..., help="new Provider ID (4-64 chars: letters, digits, - _)")):
    """Change the Provider ID. Takes effect within seconds; no restart needed."""
    with GetDB() as db:
        st = happ.load(db)
        try:
            st = happ.HappSettings(**{**st.model_dump(), "provider_id": provider_id, "enabled": True})
        except ValueError as exc:
            console.print(f"[red]{exc}[/]")
            raise typer.Exit(1)
        happ.save(db, st)
    console.print(f"[green]Provider ID set to {provider_id}[/]")


@app.command(name="off")
def off():
    """Stop adding Happ lines to subscriptions (the Provider ID is kept)."""
    with GetDB() as db:
        st = happ.load(db)
        happ.save(db, happ.HappSettings(**{**st.model_dump(), "enabled": False}))
    console.print("Happ lines are off.")


@app.command(name="on")
def on():
    """Add Happ lines to subscriptions again."""
    with GetDB() as db:
        st = happ.load(db)
        happ.save(db, happ.HappSettings(**{**st.model_dump(), "enabled": True}))
    console.print("Happ lines are on.")
