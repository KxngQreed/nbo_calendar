"""`nbo status`: what's in the queue, when things last ran, and what's due next."""

from __future__ import annotations

from datetime import datetime

from rich.table import Table

from nbo.cli import ui
from nbo.core.models import LeadState
from nbo.core.schedule import describe, next_run
from nbo.core.settings import SECRET_HELP, Settings
from nbo.storage.db import Store

QUEUE_LABELS = [
    (LeadState.PENDING, "Waiting to be processed"),
    (LeadState.PROCESSING, "Being processed now"),
    (LeadState.NEEDS_REVIEW, "Needs a human check"),
    (LeadState.NEEDS_MEDIA, "Waiting for a screenshot or file"),
    (LeadState.FAILED, "Failed (use retry)"),
    (LeadState.DONE, "Done"),
]

SECRET_LABELS = {
    "anthropic_api_key": "Anthropic (AI)",
    "telegram_bot_token": "Telegram bot",
    "telegram_group_id": "Telegram team group",
    "notion_api_key": "Notion key",
    "notion_database_id": "Notion database",
}


def run_status() -> None:
    ui.banner("Status")
    settings = Settings.load()
    settings.paths.ensure()
    store = Store(settings.paths.database)
    config = settings.config
    tz = config.tz
    now = datetime.now(tz)

    # Queue
    counts = store.lead_counts()
    queue = Table(title="Links and posters", title_justify="left", show_header=False,
                  box=None, padding=(0, 2))
    queue.add_column()
    queue.add_column(justify="right")
    for state, text in QUEUE_LABELS:
        value = counts[state]
        style = {LeadState.FAILED: "red", LeadState.NEEDS_REVIEW: "yellow"}.get(state, "")
        queue.add_row(text, f"[{style}]{value}[/]" if style and value else str(value))
    ui.console.print(queue)

    _listener_section(settings, store)

    # Events
    upcoming = store.upcoming_event_count()
    review = store.event_status_counts().get("needs_review", 0)
    ui.heading("Events")
    ui.console.print(f"  Upcoming events saved: [bold]{upcoming}[/]")
    if review:
        ui.warn(f"{review} event(s) need a human check")

    # Runs and schedule
    ui.heading("Runs")
    last = store.last_run("pipeline")
    if last is None:
        ui.console.print("  Last run: [dim]never[/]")
    else:
        result = {"ok": "[green]finished[/]", "running": "[cyan]still running[/]"}.get(
            last.status, f"[red]{last.status}[/]")
        ui.console.print(f"  Last run: {ui.ago(last.started_at)} ({result})")
    upcoming_run = next_run(config.schedule, tz, now)
    ui.console.print(f"  Schedule: {describe(config.schedule)} (Nairobi time)")
    ui.console.print(f"  Next run: {upcoming_run:%A %d %B, %H:%M}")
    if store.get_meta("scheduler_installed") != "yes":
        ui.hint("Automatic running isn't switched on yet on this computer.")

    # AI spend
    ui.heading("AI spending this month")
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    spent = store.ai_spend_since(month_start)
    budget = config.ai.monthly_budget_usd
    share = spent / budget if budget else 0
    colour = "green" if share < 0.75 else "yellow" if share < 1 else "red"
    ui.console.print(f"  [{colour}]${spent:,.2f}[/] of ${budget:,.2f} budget ({share:.0%})")

    # Setup
    missing = settings.secrets.missing(*SECRET_HELP)
    ui.heading("Setup")
    if missing:
        names = ", ".join(SECRET_LABELS[name] for name in missing)
        ui.warn(f"Not set up yet: {names}")
        ui.hint("Run `nbo setup`.")
    else:
        ui.ok("All keys are saved. Run `nbo doctor` to test the connections.")


def _listener_section(settings: Settings, store: Store) -> None:
    from nbo.listener import control

    ui.heading("Telegram listener")
    if settings.secrets.missing("telegram_bot_token", "telegram_group_id"):
        ui.console.print("  [dim]Not set up yet (run `nbo setup`).[/]")
        return
    listener = control.state(settings, store)
    if not listener.running:
        ui.warn("Not running: messages sent to the bot aren't being saved.")
        ui.hint("Run `nbo listener start` (Telegram keeps messages for about 24 hours).")
    elif listener.stale:
        ui.warn("Running, but it hasn't reached Telegram in the last few minutes.")
        ui.hint("Check the internet connection, or run `nbo listener restart`.")
    else:
        ui.ok(f"Running (started {ui.ago(listener.started_at)}).")
