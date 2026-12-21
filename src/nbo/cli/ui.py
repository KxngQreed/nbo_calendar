"""Shared look and feel for the command line: calm colours, clear tables, friendly errors."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from nbo import __version__
from nbo.core.health import CheckResult, ColumnReport, ColumnState, Status, label

console = Console(highlight=False)

ACCENT = "#e07a3f"  # warm Nairobi-sunset orange

ICONS = {
    Status.OK: "[green]✔[/]",
    Status.WARN: "[yellow]![/]",
    Status.FAIL: "[red]✖[/]",
    Status.SKIP: "[dim]–[/]",
}

FIELD_LABELS = {
    "title": "Event name",
    "date": "Date (calendar)",
    "start": "Start",
    "end": "End",
    "organizer": "Organizer",
    "lineup": "Lineup",
    "media": "Media",
    "source_link": "Source link",
    "ticket_links": "Ticket links",
    "starting_price": "Starting price",
    "about": "About",
    "venue": "Venue",
    "area": "Area",
    "category": "Category",
    "status": "Status",
    "confidence": "Confidence",
    "event_id": "Event ID",
    "platform": "Platform",
}


def banner(subtitle: str = "") -> None:
    title = Text.assemble(("Live In NBO", f"bold {ACCENT}"), ("  ·  Nairobi events", "dim"))
    body = Text(subtitle or "Collect, organise and share what's on in Nairobi.", style="")
    console.print(Panel(body, title=title, title_align="left", subtitle=f"v{__version__}",
                        subtitle_align="right", border_style=ACCENT, padding=(0, 2)))


def heading(text: str) -> None:
    console.print()
    console.rule(f"[bold]{text}[/]", style=ACCENT, align="left")


def ok(text: str) -> None:
    console.print(f"  [green]✔[/] {text}")


def warn(text: str) -> None:
    console.print(f"  [yellow]![/] {text}")


def fail(text: str) -> None:
    console.print(f"  [red]✖[/] {text}")


def hint(text: str) -> None:
    console.print(f"    [dim]→ {text}[/]")


def steps(lines: list[str]) -> None:
    for number, line in enumerate(lines, start=1):
        console.print(f"  [bold {ACCENT}]{number}.[/] {line}")


def checks_table(results: list[CheckResult]) -> Table:
    table = Table(show_header=False, box=None, padding=(0, 1), expand=False)
    table.add_column(width=2)
    table.add_column(style="bold", no_wrap=True)
    table.add_column()
    for result in results:
        detail = Text(result.detail)
        if result.fix and result.status in {Status.FAIL, Status.WARN}:
            detail.append(f"\n→ {result.fix}", style="dim")
        table.add_row(ICONS[result.status], result.name, detail)
    return table


def columns_table(report: ColumnReport) -> Table:
    table = Table(title=f"Notion columns in “{report.database_title}”", title_justify="left",
                  header_style="bold", border_style="dim")
    table.add_column("Information")
    table.add_column("Your column")
    table.add_column("Type")
    table.add_column("")
    table.add_column("Note", style="dim")
    icons = {
        ColumnState.OK: "[green]✔[/]",
        ColumnState.WRONG_TYPE: "[yellow]wrong type[/]",
        ColumnState.MISSING: "[red]missing[/]",
        ColumnState.TO_ADD: "[cyan]to add[/]",
        ColumnState.OPTIONAL: "[dim]optional[/]",
    }
    for row in report.rows:
        table.add_row(
            FIELD_LABELS.get(row.field, row.field),
            row.column,
            label(row.actual_type) if row.actual_type else "—",
            icons[row.state],
            row.note,
        )
    return table


def unused_columns(report: ColumnReport) -> None:
    """List the database columns that weren't matched to anything, so typos are easy to spot."""
    if not report.unused:
        return
    names = ", ".join(f"“{name}” ({label(kind)})" for name, kind in report.unused.items())
    console.print(f"  [dim]Other columns in your database: {names}[/]")


def error_panel(message: str, fix: str | None = None, log_file: Path | None = None) -> None:
    body = Text(message)
    if fix:
        body.append(f"\n\n→ {fix}", style="bold")
    if log_file:
        body.append(f"\n\nDetails were saved to {log_file}", style="dim")
    console.print(Panel(body, title="[bold red]Something needs attention[/]", title_align="left",
                        border_style="red", padding=(1, 2)))


def ago(moment: datetime | None, now: datetime | None = None) -> str:
    """'just now', '5 minutes ago', '3 days ago'."""
    if moment is None:
        return "never"
    seconds = int(((now or datetime.now(UTC)) - moment).total_seconds())
    if seconds < 60:
        return "just now"
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            count = seconds // size
            return f"{count} {unit}{'s' if count != 1 else ''} ago"
    return "just now"
