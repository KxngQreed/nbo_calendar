from __future__ import annotations

import pytest

from nbo.core.errors import ConfigError
from nbo.core.paths import Paths, find_home
from nbo.core.settings import AppConfig, Settings, load_config, load_secrets


def test_defaults_without_config_file(isolated_home: Paths) -> None:
    config = load_config(isolated_home)
    assert config.ai.model == "claude-sonnet-5-5"
    assert config.notion.columns["start"] == "Start date and time"


def test_default_file_matches_model_defaults(settings: Settings) -> None:
    assert settings.config == AppConfig()


def test_broken_yaml_names_the_line(paths: Paths) -> None:
    paths.config_file.write_text("ai:\n  model: [unclosed\n", encoding="utf-8")
    with pytest.raises(ConfigError) as exc:
        load_config(paths)
    assert "line" in exc.value.message


def test_invalid_values_are_listed_in_plain_english(paths: Paths) -> None:
    paths.config_file.write_text(
        "schedule:\n  days: [mon, funday]\n  time: '25:00'\nai:\n  confidence_threshold: 2\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError) as exc:
        load_config(paths)
    message = exc.value.message
    assert "schedule → days" in message
    assert "schedule → time" in message
    assert "ai → confidence_threshold" in message


def test_unknown_notion_field_is_rejected(paths: Paths) -> None:
    paths.config_file.write_text("notion:\n  columns:\n    venu: Venue\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="venu"):
        load_config(paths)


def test_partial_column_mapping_keeps_defaults(paths: Paths) -> None:
    paths.config_file.write_text("notion:\n  columns:\n    title: Event\n", encoding="utf-8")
    columns = load_config(paths).notion.columns
    assert columns["title"] == "Event"
    assert columns["about"] == "About"


def test_schedule_is_normalised(paths: Paths) -> None:
    paths.config_file.write_text("schedule:\n  days: [Monday, THU]\n  time: '6:00'\n",
                                 encoding="utf-8")
    schedule = load_config(paths).schedule
    assert schedule.days == ["mon", "thu"]
    assert schedule.time == "06:00"


def test_secrets_from_env_file(paths: Paths) -> None:
    paths.env_file.write_text('TELEGRAM_BOT_TOKEN="123:abc"\nNOTION_DATABASE_ID=\n',
                              encoding="utf-8")
    secrets = load_secrets(paths)
    assert secrets.get("telegram_bot_token") == "123:abc"
    assert secrets.get("notion_database_id") is None  # blank means missing


def test_environment_variable_overrides_env_file(paths: Paths,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    paths.env_file.write_text("ANTHROPIC_API_KEY=from-file\n", encoding="utf-8")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-environment")
    assert load_secrets(paths).get("anthropic_api_key") == "from-environment"


def test_require_lists_every_missing_secret_with_help(settings: Settings) -> None:
    with pytest.raises(ConfigError) as exc:
        settings.secrets.require("notion_api_key", "telegram_bot_token")
    assert "notion.so/my-integrations" in exc.value.message
    assert "@BotFather" in exc.value.message
    assert exc.value.hint and "nbo setup" in exc.value.hint


def test_home_is_found_from_a_subfolder(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NBO_HOME")
    (tmp_path / "config.yaml").write_text("{}", encoding="utf-8")
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    assert find_home(nested) == tmp_path.resolve()
