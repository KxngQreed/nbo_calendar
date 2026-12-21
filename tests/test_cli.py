from __future__ import annotations

import sys

import pytest
from typer.testing import CliRunner

from nbo.cli import app as cli_app
from nbo.cli.setup_wizard import save_env, set_config_column
from nbo.core.paths import Paths
from nbo.core.settings import load_config, load_secrets

runner = CliRunner()


def test_version() -> None:
    result = runner.invoke(cli_app.app, ["version"])
    assert result.exit_code == 0 and "0.1.0" in result.output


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
