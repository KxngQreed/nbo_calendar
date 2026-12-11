"""`nbo doctor`: check everything and say how to fix what's wrong."""

from __future__ import annotations

from nbo.cli import ui
from nbo.core import health
from nbo.core.health import Status
from nbo.core.settings import Settings


def run_doctor(online: bool = True) -> bool:
    """Show every check. Returns True if nothing failed."""
    ui.banner("Health check")
    settings = Settings.load()
    with ui.console.status("Checking settings, database and connections…", spinner="dots"):
        results, report = health.run_all(settings, online=online)

    ui.console.print()
    ui.console.print(ui.checks_table(results))
    if report is not None:
        ui.console.print()
        ui.console.print(ui.columns_table(report))
        if report.detected_title_column:
            ui.hint(f"Run `nbo setup` to use “{report.detected_title_column}” as the event name.")

    failed = [r for r in results if r.status is Status.FAIL]
    warnings = [r for r in results if r.status is Status.WARN]
    ui.console.print()
    if failed:
        ui.fail(f"{len(failed)} problem(s) to fix. The fix is shown under each one.")
    elif warnings:
        ui.warn(f"Working, with {len(warnings)} thing(s) worth fixing.")
    else:
        ui.ok("Everything looks good.")
    if not online:
        ui.hint("Connections weren't checked (offline mode).")
    return not failed
