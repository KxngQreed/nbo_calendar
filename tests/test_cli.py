from __future__ import annotations

import sys

import pytest
from typer.testing import CliRunner

from nbo import __version__
from nbo.cli import app as cli_app
from nbo.cli.setup_wizard import set_config_column
from nbo.core.envfile import save_env
from nbo.core.paths import Paths
from nbo.core.settings import load_config, load_secrets

runner = CliRunner()


def test_version() -> None:
    result = runner.invoke(cli_app.app, ["version"])
    assert result.exit_code == 0 and __version__ in result.output


def test_status_on_fresh_install(paths: Paths) -> None:
    result = runner.invoke(cli_app.app, ["status"])
    assert result.exit_code == 0, result.output
    assert "Waiting to be processed" in result.output
    assert "Mondays and Thursdays at 6:00 AM" in result.output
    assert "nbo setup" in result.output


def test_doctor_offline(paths: Paths) -> None:
    result = runner.invoke(cli_app.app, ["doctor", "--offline"])
    assert result.exit_code == 0, result.output
    assert "Database and logs" in result.output


def test_broken_config_shows_friendly_message_not_traceback(
    paths: Paths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paths.config_file.write_text("ai:\n  confidence_threshold: 5\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["nbo", "status"])
    with pytest.raises(SystemExit) as exc:
        cli_app.main()
    assert exc.value.code == 1
    output = capsys.readouterr().out
    assert "confidence_threshold" in output
    assert "Traceback" not in output


def test_unexpected_error_goes_to_log_with_secrets_masked(
    paths: Paths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    token = "123456789:AAH-abcdefghijklmnopqrstuvwxyz012345"

    def explode() -> None:
        raise RuntimeError(f"request to https://api.telegram.org/bot{token}/getMe failed")

    monkeypatch.setattr(cli_app, "run_status", explode)
    monkeypatch.setattr(sys, "argv", ["nbo", "status"])
    with pytest.raises(SystemExit):
        cli_app.main()
    output = capsys.readouterr()
    assert "Something unexpected went wrong" in output.out
    assert "Traceback" not in output.out and token not in output.out + output.err
    log_text = (paths.logs_dir / "nbo-cli.log").read_text(encoding="utf-8")
    assert "RuntimeError" in log_text and token not in log_text


def test_save_env_creates_and_updates(paths: Paths) -> None:
    save_env(paths, "TELEGRAM_BOT_TOKEN", "111:first")
    save_env(paths, "TELEGRAM_BOT_TOKEN", "222:second")
    save_env(paths, "NOTION_DATABASE_ID", "abc")
    text = paths.env_file.read_text(encoding="utf-8")
    assert text.count("TELEGRAM_BOT_TOKEN") == 1 and text.startswith("# Live In NBO")
    secrets = load_secrets(paths)
    assert secrets.get("telegram_bot_token") == "222:second"
    assert secrets.get("notion_database_id") == "abc"


def test_set_config_column_keeps_comments(paths: Paths) -> None:
    assert set_config_column(paths.config_file, "title", "Event")
    text = paths.config_file.read_text(encoding="utf-8")
    assert "# Live In NBO settings" in text
    assert load_config(paths).notion.columns["title"] == "Event"
    assert load_config(paths).ai.model == "claude-sonnet-5-5"


def test_set_config_column_quotes_awkward_names(paths: Paths) -> None:
    set_config_column(paths.config_file, "starting_price", "Price: KES")
    set_config_column(paths.config_file, "about", "#Notes")
    set_config_column(paths.config_file, "start", "Start Date & Time")
    columns = load_config(paths).notion.columns
    assert columns["starting_price"] == "Price: KES"
    assert columns["about"] == "#Notes"
    assert columns["start"] == "Start Date & Time"


def test_set_config_column_adds_a_missing_line(paths: Paths) -> None:
    text = paths.config_file.read_text(encoding="utf-8").replace("    venue: Venue\n", "")
    paths.config_file.write_text(text, encoding="utf-8")
    assert set_config_column(paths.config_file, "venue", "Place")
    assert load_config(paths).notion.columns["venue"] == "Place"


def test_columns_command_applies_suggestions(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nbo.cli import setup_wizard
    from nbo.utils.services import NotionSchema

    paths.env_file.write_text("NOTION_API_KEY=secret_x\nNOTION_DATABASE_ID=db\n",
                              encoding="utf-8")
    schema = NotionSchema("Nairobi Events", {
        "Name": "title", "Date": "date", "Organizer": "rich_text", "Media": "files",
        "Start Date & Time": "date", "End Date & Time": "date", "Line up": "rich_text",
        "Source link": "url", "Ticket Links": "url", "Starting Ticket Price": "number",
        "Description": "rich_text",
    })
    monkeypatch.setattr(setup_wizard.NotionAPI, "database_schema", lambda self, _id: schema)
    result = runner.invoke(cli_app.app, ["columns"], input="y\n")
    assert result.exit_code == 0, result.output
    assert "Use these matches?" in result.output
    assert "Your Notion columns are ready." in result.output
    columns = load_config(paths).notion.columns
    assert columns["lineup"] == "Line up" and columns["about"] == "Description"
    assert columns["source_link"] == "Source link"


# ── Phase 2 commands ──────────────────────────────────────────────────────────


def test_add_links_and_repeat(paths: Paths) -> None:
    result = runner.invoke(cli_app.app, ["add", "https://example.com/gig?utm_source=x",
                                         "instagram.com/reel/AB1", "--note", "Saturday"])
    assert result.exit_code == 0, result.output
    assert "Added 2 new" in result.output
    again = runner.invoke(cli_app.app, ["add", "https://example.com/gig"])
    assert "Added 0 new, 1 already saved" in again.output


def test_add_dry_run_saves_nothing(paths: Paths) -> None:
    result = runner.invoke(cli_app.app, ["add", "https://example.com/x", "--dry-run"])
    assert "Would add 1 new" in result.output
    from nbo.storage.db import Store
    assert Store(paths.database).recent_leads() == []


def test_add_missing_file_is_a_friendly_error(paths: Paths) -> None:
    result = runner.invoke(cli_app.app, ["add", "no-such-poster.jpg"])
    assert result.exit_code == 1
    assert "Couldn't find" in result.output


def test_add_asks_when_given_nothing(paths: Paths) -> None:
    result = runner.invoke(cli_app.app, ["add"],
                           input="https://example.com/a https://example.com/b\n\nFriday\n")
    assert result.exit_code == 0, result.output
    assert "Added 2 new" in result.output


def test_collect_without_feeds_explains(paths: Paths) -> None:
    result = runner.invoke(cli_app.app, ["collect"])
    assert result.exit_code == 0
    assert "No feeds or websites" in result.output


def test_listener_status_when_stopped(paths: Paths) -> None:
    result = runner.invoke(cli_app.app, ["listener", "status"])
    assert result.exit_code == 0, result.output
    assert "set up yet" in result.output
    stop = runner.invoke(cli_app.app, ["listener", "stop"])
    assert "wasn't running" in stop.output


def test_status_shows_listener(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:" + "A" * 35)
    monkeypatch.setenv("TELEGRAM_GROUP_ID", "-100500")
    listener = runner.invoke(cli_app.app, ["listener", "status"])
    assert "not running" in listener.output
    result = runner.invoke(cli_app.app, ["status"])
    assert "Telegram listener" in result.output and "nbo listener start" in result.output
