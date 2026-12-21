"""Screens for `nbo add`, `nbo collect` and `nbo listener`."""

from __future__ import annotations

import os
import signal
from pathlib import Path
from typing import TYPE_CHECKING

from rich.prompt import Prompt
from rich.table import Table

from nbo.cli import ui
from nbo.core.collect import run_collect
from nbo.core.errors import NboError
from nbo.core.ingest import plan_add, queue_leads
from nbo.core.models import RawLead
from nbo.core.settings import Settings
from nbo.storage.db import Store

if TYPE_CHECKING:
    from nbo.listener.control import ListenerState

# ── nbo add ───────────────────────────────────────────────────────────────────


def _describe(lead: RawLead, file_names: dict[str, str] | None = None) -> str:
    if lead.urls:
        first = lead.urls[0]
        more = f" (+{len(lead.urls) - 1} more)" if len(lead.urls) > 1 else ""
        return first + more
    if lead.file_paths:
        names = ", ".join((file_names or {}).get(path) or Path(path).name
                          for path in lead.file_paths[:2])
        more = f" (+{len(lead.file_paths) - 2} more)" if len(lead.file_paths) > 2 else ""
        return f"file: {names}{more}"
    text = " ".join(lead.text.split())
    return f"“{text[:60]}…”" if len(text) > 60 else f"“{text}”"


def _ask_items() -> tuple[list[str], str]:
    ui.console.print(
        "Paste links, or drag posters, videos, .txt files or folders into this window.\n"
        "Press Enter on an empty line when you're done.\n"
    )
    items: list[str] = []
    while True:
        line = Prompt.ask(f"  [{ui.ACCENT}]+[/]", default="", show_default=False).strip()
        if not line:
            break
        # Dragging several files in gives one line of quoted paths; links may be space-separated.
        items += _split_line(line)
    note = ""
    if items:
        note = Prompt.ask("  Anything to add about these? (optional)", default="",
                          show_default=False)
    return items, note


def _split_line(line: str) -> list[str]:
    parts: list[str] = []
    current = ""
    quote = ""
    for char in line:
        if quote:
            if char == quote:
                quote = ""
            else:
                current += char
        elif char in "\"'" and not current:
            quote = char
        elif char.isspace():
            if current:
                parts.append(current)
            current = ""
        else:
            current += char
    if current:
        parts.append(current)
    # A path with spaces that wasn't quoted: keep the line whole if it exists as a file.
    if len(parts) > 1 and os.path.exists(line.strip().strip("\"'")):
        return [line.strip().strip("\"'")]
    return parts


def run_add(items: list[str], note: str = "", together: bool = False,
            dry_run: bool = False) -> None:
    ui.banner("Add links and posters")
    settings = Settings.load()
    settings.paths.ensure()
    if not items and not note:
        items, note = _ask_items()
        if not items and not note:
            ui.console.print("[dim]Nothing added.[/]")
            return
    plan = plan_add(items, settings.paths.media_dir, note=note, together=together,
                    max_file_mb=settings.config.pipeline.max_download_mb * 10)
    store = Store(settings.paths.database)
    result = queue_leads(store, plan.leads, dry_run=dry_run)

    table = Table(show_header=False, box=None, padding=(0, 1))
    table.add_column(width=2)
    table.add_column(overflow="fold")
    for lead in result.added:
        table.add_row("[green]✔[/]", _describe(lead, plan.file_names))
    for lead in result.duplicates:
        table.add_row("[dim]=[/]", f"[dim]{_describe(lead, plan.file_names)} (already saved)[/]")
    for problem in plan.problems:
        table.add_row("[red]✖[/]", problem)
    ui.console.print(table)

    verb = "Would add" if dry_run else "Added"
    ui.console.print(
        f"\n{verb} [bold]{len(result.added)}[/] new, "
        f"{len(result.duplicates)} already saved, {len(plan.problems)} skipped."
    )
    if result.added and not dry_run:
        ui.hint("They'll be read and added to Notion in the next pipeline run.")
    if not result.added and plan.problems and not result.duplicates:
        raise NboError("Nothing could be added.", hint="Check the links or file names above.")


# ── nbo collect ───────────────────────────────────────────────────────────────


def run_collect_screen(dry_run: bool = False) -> None:
    ui.banner("Collect from websites and feeds")
    settings = Settings.load()
    config = settings.config
    if not config.plugins.sources:
        ui.warn("No sources are switched on (plugins → sources in config.yaml).")
        ui.hint("Add `sources: [rss, web]` under plugins in config.yaml.")
        return
    if not (config.rss_feeds or config.websites):
        ui.warn("No feeds or websites are listed yet.")
        ui.hint("Add them under rss_feeds: and websites: in config.yaml (examples are there).")
        return
    with ui.console.status("Checking feeds and websites…"):
        report = run_collect(settings, dry_run=dry_run)
    table = Table(box=None, padding=(0, 2))
    table.add_column("Source")
    table.add_column("New", justify="right")
    table.add_column("Already seen", justify="right")
    table.add_column("Problems", justify="right")
    for item in report.sources:
        problems = f"[red]{len(item.problems)}[/]" if item.problems else "0"
        table.add_row(item.name, str(item.added), str(item.duplicates), problems)
    ui.console.print(table)
    for item in report.sources:
        for problem in item.problems:
            ui.warn(f"{item.name}: {problem}")
    verb = "would be added" if dry_run else "added to the queue"
    ui.console.print(f"\n[bold]{report.added}[/] new lead(s) {verb}.")


# ── nbo listener ──────────────────────────────────────────────────────────────


def _format_state(listener_state: ListenerState) -> None:
    if not listener_state.running:
        ui.warn("The Telegram listener is not running, so new messages aren't being saved.")
        ui.hint("Start it with `nbo listener start`. Telegram keeps messages for about "
                "24 hours, so start it within a day to catch up.")
        return
    age = listener_state.heartbeat_seconds
    since = f"{age:.0f}s ago" if age is not None else "not yet"
    if listener_state.stale:
        ui.warn(f"The listener is running but hasn't reached Telegram recently "
                f"(last check: {since}).")
        ui.hint("Check the internet connection. If it continues, run `nbo listener restart`.")
    else:
        ui.ok(f"The Telegram listener is running (last check {since}).")


def run_listener_status() -> None:
    from nbo.listener import control

    ui.banner("Telegram listener")
    settings = Settings.load()
    settings.paths.ensure()
    if settings.secrets.missing("telegram_bot_token", "telegram_group_id"):
        ui.warn("The Telegram bot isn't set up yet.")
        ui.hint("Run `nbo setup` to connect the bot and the team group.")
        return
    _format_state(control.state(settings))


def run_listener_start() -> None:
    from nbo.listener import control

    ui.banner("Telegram listener")
    settings = Settings.load()
    with ui.console.status("Starting the listener…"):
        listener_state = control.start_background(settings)
    _format_state(listener_state)
    if listener_state.running:
        ui.hint("It keeps running after you close this window. "
                "Stop it with `nbo listener stop`. After restarting the computer, start it "
                "again.")


def run_listener_stop() -> None:
    from nbo.listener import control

    settings = Settings.load()
    if control.stop(settings):
        ui.ok("The Telegram listener has stopped.")
    else:
        ui.console.print("The Telegram listener wasn't running.")


def _interrupt(signum: int, frame: object) -> None:
    raise KeyboardInterrupt


def run_listener_foreground() -> None:
    """`nbo listener run`: listen in this window until Ctrl+C (also used by `start`)."""
    from nbo.listener import control
    from nbo.listener.telegram import STOP_KEY, TelegramListener
    from nbo.utils.logging import setup_logging

    settings = Settings.load()
    paths = settings.paths
    paths.ensure()
    other = control.running_process(paths)
    if other is not None and other.pid != os.getpid():
        raise NboError("The Telegram listener is already running in the background.",
                       hint="Use `nbo listener stop` first, or `nbo listener status`.")
    interactive = os.isatty(0) if hasattr(os, "isatty") else False
    setup_logging(paths.logs_dir, "listener", "INFO" if interactive else "ERROR")
    store = Store(paths.database)
    store.set_meta(STOP_KEY, "0")
    control.write_pid(paths)
    if os.name != "nt":  # `nbo listener stop` sends SIGTERM: exit cleanly
        signal.signal(signal.SIGTERM, _interrupt)
    try:
        if interactive:
            ui.ok("Listening for Telegram messages. Press Ctrl+C to stop.")
        TelegramListener(settings, store).run()
    finally:
        control.clear_pid(paths)
