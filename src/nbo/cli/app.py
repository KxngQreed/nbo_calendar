"""The `nbo` command. With no arguments it opens a simple numbered menu."""

from __future__ import annotations

import sys
from collections.abc import Callable

import typer
from loguru import logger
from rich.prompt import Prompt

from nbo import __version__
from nbo.cli import ui
from nbo.cli.doctor import run_doctor
from nbo.cli.ingest_cmds import (
    run_add,
    run_collect_screen,
    run_listener_foreground,
    run_listener_start,
    run_listener_status,
    run_listener_stop,
)
from nbo.cli.setup_wizard import run_columns, run_setup
from nbo.cli.status import run_status
from nbo.core.errors import NboError
from nbo.core.paths import get_paths
from nbo.utils.logging import current_log_file, setup_logging

app = typer.Typer(
    add_completion=False,
    pretty_exceptions_enable=False,  # users never see tracebacks; they go to the log file
    rich_markup_mode="rich",
    help="Live In NBO: collect, organise and share Nairobi events. Run [bold]nbo[/] for the menu.",
)


@app.callback(invoke_without_command=True)
def _root(
    ctx: typer.Context,
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show detailed progress."),
) -> None:
    if ctx.invoked_subcommand is None:
        run_menu()


@app.command()
def setup() -> None:
    """Connect the AI, Telegram and Notion, step by step."""
    run_setup()


@app.command()
def doctor(
    offline: bool = typer.Option(False, "--offline", help="Skip the internet checks."),
) -> None:
    """Check that everything is set up correctly, and show how to fix problems."""
    if not run_doctor(online=not offline):
        raise typer.Exit(1)


@app.command()
def columns() -> None:
    """Check how your Notion columns match, and accept suggested matches."""
    run_columns()


@app.command()
def status() -> None:
    """Show the queue, recent runs, the schedule and AI spending."""
    run_status()


@app.command()
def add(
    items: list[str] = typer.Argument(  # noqa: B008
        None, help="Links, posters, videos, .txt files or folders.", show_default=False),
    note: str = typer.Option("", "--note", "-n", help="Extra details to keep with them."),
    together: bool = typer.Option(
        False, "--together", "-t", help="Everything given is about ONE event."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would be added."),
) -> None:
    """Add event links, posters or videos to the queue. With nothing given, it asks."""
    run_add(items or [], note=note, together=together, dry_run=dry_run)


@app.command()
def collect(
    dry_run: bool = typer.Option(False, "--dry-run", help="Check, but don't queue anything."),
) -> None:
    """Check the RSS feeds and websites in config.yaml for new events."""
    run_collect_screen(dry_run=dry_run)


listener_app = typer.Typer(
    help="The Telegram bot listener, which saves what the team sends the bot.",
    no_args_is_help=True,
)
app.add_typer(listener_app, name="listener")


@listener_app.command("start")
def listener_start() -> None:
    """Start listening in the background (keeps running after you close the window)."""
    run_listener_start()


@listener_app.command("stop")
def listener_stop() -> None:
    """Stop the background listener."""
    run_listener_stop()


@listener_app.command("restart")
def listener_restart() -> None:
    """Stop and start the background listener."""
    run_listener_stop()
    run_listener_start()


@listener_app.command("status")
def listener_status() -> None:
    """Is the listener running?"""
    run_listener_status()


@listener_app.command("run")
def listener_run() -> None:
    """Listen in this window until Ctrl+C (useful to watch what it does)."""
    run_listener_foreground()


@app.command()
def version() -> None:
    """Show the version number."""
    ui.console.print(f"Live In NBO {__version__}")


# ── menu ──────────────────────────────────────────────────────────────────────

MenuItem = tuple[str, str, Callable[[], object]]

def _listener_menu() -> None:
    from nbo.core.settings import Settings
    from nbo.listener import control

    settings = Settings.load()
    settings.paths.ensure()
    if control.state(settings).running:
        run_listener_status()
        if Prompt.ask("\n  Stop it?", choices=["y", "n"], default="n") == "y":
            run_listener_stop()
    else:
        run_listener_start()


MENU: list[MenuItem] = [
    ("1", "Add links or posters", lambda: run_add([])),
    ("2", "Collect from websites and feeds", run_collect_screen),
    ("3", "Telegram listener (start / stop)", _listener_menu),
    ("4", "Status", run_status),
    ("5", "Health check", lambda: run_doctor(online=True)),
    ("6", "Set up or change keys", run_setup),
    ("7", "Check Notion columns", run_columns),
]

COMING_SOON = ["Run the pipeline", "Review events", "Graphics and digest"]


def run_menu() -> None:
    while True:
        ui.console.clear()
        ui.banner()
        ui.console.print()
        for key, label, _ in MENU:
            ui.console.print(f"  [bold {ui.ACCENT}]{key}[/]  {label}")
        ui.console.print(f"  [bold {ui.ACCENT}]0[/]  Exit")
        ui.console.print(f"\n  [dim]Coming in the next updates: {', '.join(COMING_SOON)}[/]\n")
        choice = Prompt.ask("  Choose a number", choices=[k for k, *_ in MENU] + ["0"],
                            show_choices=False)
        if choice == "0":
            return
        action = next(item[2] for item in MENU if item[0] == choice)
        ui.console.clear()
        try:
            action()
        except NboError as exc:
            _show_error(exc)
        except (KeyboardInterrupt, EOFError):
            ui.console.print("\n  [dim]Stopped.[/]")
        except Exception:
            _show_unexpected()
        Prompt.ask("\n  Press Enter to go back to the menu", default="", show_default=False)


# ── error handling ────────────────────────────────────────────────────────────


def _show_error(exc: NboError) -> None:
    logger.warning("{}: {}", type(exc).__name__, exc.message)
    ui.error_panel(exc.message, exc.hint)


def _show_unexpected() -> None:
    logger.exception("Unexpected error")
    ui.error_panel(
        "Something unexpected went wrong.",
        "Run `nbo doctor`. If the problem continues, send the log file to the maintainer.",
        current_log_file(),
    )


def main() -> None:
    """Entry point for the `nbo` command."""
    verbose = any(arg in {"-v", "--verbose"} for arg in sys.argv[1:])
    try:
        setup_logging(get_paths().logs_dir, "cli", "INFO" if verbose else "WARNING")
    except OSError:
        logger.remove()  # can't write logs (e.g. read-only folder): carry on without them
    logger.debug("nbo {} started: {}", __version__, sys.argv[1:])
    try:
        app()
    except NboError as exc:
        _show_error(exc)
        sys.exit(1)
    except (KeyboardInterrupt, EOFError):
        ui.console.print("\n[dim]Stopped.[/]")
        sys.exit(130)
    except Exception:
        _show_unexpected()
        sys.exit(1)


if __name__ == "__main__":
    main()
