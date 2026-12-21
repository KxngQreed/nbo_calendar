from __future__ import annotations

from nbo.core.health import ColumnState, Status, compare_columns, run_all
from nbo.core.settings import DEFAULT_COLUMNS, Settings
from nbo.utils.services import NotionSchema

# The team's real columns, plus a title column with a different name.
TEAM_COLUMNS = {
    "Event": "title",
    "Date": "date",
    "Organizer": "rich_text",
    "Lineup": "multi_select",
    "Media": "files",
    "Source Link": "url",
    "Start date and time": "date",
    "End date and time": "date",
    "Ticket links": "url",
    "Starting Ticket Price": "rich_text",  # wrong type: should be Number
    "About": "rich_text",
}


def report_for(properties: dict[str, str]):  # type: ignore[no-untyped-def]
    return compare_columns(NotionSchema("Events", properties), dict(DEFAULT_COLUMNS))


def by_field(report):  # type: ignore[no-untyped-def]
    return {row.field: row for row in report.rows}


def test_title_column_with_another_name_is_detected() -> None:
    report = report_for(TEAM_COLUMNS)
    assert report.detected_title_column == "Event"
    assert by_field(report)["title"].state is ColumnState.MISSING


def test_wrong_type_is_reported_with_fix() -> None:
    row = by_field(report_for(TEAM_COLUMNS))["starting_price"]
    assert row.state is ColumnState.WRONG_TYPE
    assert "Number" in row.note


def test_pipeline_columns_are_to_add_not_errors() -> None:
    report = report_for(TEAM_COLUMNS)
    rows = by_field(report)
    for field in ("venue", "area", "category", "status", "confidence", "event_id", "platform"):
        assert rows[field].state is ColumnState.TO_ADD
    assert {row.field for row in report.problems} == {"title", "starting_price"}


def test_single_url_ticket_column_gets_a_note() -> None:
    assert "one link" in by_field(report_for(TEAM_COLUMNS))["ticket_links"].note


def test_offline_doctor_on_fresh_install(settings: Settings) -> None:
    results, report = run_all(settings, online=False)
    statuses = {result.name: result.status for result in results}
    assert report is None
    assert statuses["Python"] is Status.OK
    assert statuses["Database and logs"] is Status.OK
    assert statuses["Plugins"] is Status.OK
    assert statuses["Settings files"] is Status.WARN  # no .env yet


def test_bad_plugin_name_fails_the_plugin_check(settings: Settings) -> None:
    settings.config.plugins.sinks = ["notoin"]
    results, _ = run_all(settings, online=False)
    plugin = next(result for result in results if result.name == "Plugins")
    assert plugin.status is Status.FAIL and "notoin" in plugin.detail


# ── suggested matches ─────────────────────────────────────────────────────────

# Near-miss names, like a real database that grew over time.
NEAR_MISS = {
    "Name": "title",
    "Date": "date",
    "Organizer": "rich_text",
    "Media": "files",
    "Start Date & Time": "date",      # different case and "&"
    "End date/time": "date",          # different punctuation
    "Line up": "rich_text",           # common alternative spelling
    "Reel link": "url",               # name from the old prototype
    "Tickets": "url",
    "Ticket Price": "number",
    "Description": "rich_text",
    "Location": "rich_text",
    "Notes to self": "rich_text",     # unrelated: must not be matched
}


def test_near_miss_names_are_suggested() -> None:
    report = report_for(NEAR_MISS)
    assert report.suggestions == {
        "start": "Start Date & Time",
        "end": "End date/time",
        "lineup": "Line up",
        "source_link": "Reel link",
        "ticket_links": "Tickets",
        "starting_price": "Ticket Price",
        "about": "Description",
        "area": "Location",
    }
    assert "Did you mean “Description”" in by_field(report)["about"].note


def test_unmatched_columns_are_listed() -> None:
    assert report_for(NEAR_MISS).unused == {"Notes to self": "rich_text"}


def test_a_column_is_never_suggested_twice() -> None:
    report = report_for({"Name": "title", "Date": "date", "Price": "number"})
    assert list(report.suggestions.values()).count("Price") == 1


def test_wrong_type_suggestion_says_so() -> None:
    row = by_field(report_for({"Name": "title", "Ticket Price": "rich_text"}))["starting_price"]
    assert row.suggestion == "Ticket Price" and "would need to be Number" in row.note


def test_unrelated_names_are_not_guessed() -> None:
    report = report_for({"Name": "title", "Mood": "select", "Budget": "number"})
    assert "starting_price" not in report.suggestions
    assert by_field(report)["about"].note == "Not found in your database"


def test_accepting_suggestions_clears_the_problems() -> None:
    columns = dict(DEFAULT_COLUMNS)
    columns.update(report_for(NEAR_MISS).suggestions)
    report = compare_columns(NotionSchema("Events", NEAR_MISS), columns)
    assert report.problems == [] and report.suggestions == {}
