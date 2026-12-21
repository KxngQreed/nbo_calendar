"""Settings: private keys from .env and everyday options from config.yaml.

Both are validated when loaded. Problems become a ConfigError with a plain-English message
that names the setting and says how to fix it.
"""

from __future__ import annotations

import re
from functools import cached_property
from importlib import resources
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from nbo.core.errors import ConfigError
from nbo.core.paths import Paths, get_paths
from nbo.utils.masking import register_secret

Weekday = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
PluginKind = Literal["sources", "extractors", "sinks", "renderers", "notifiers"]


# ── Secrets (.env) ────────────────────────────────────────────────────────────

# Where to get each secret, shown whenever one is missing.
SECRET_HELP: dict[str, str] = {
    "anthropic_api_key": "Anthropic API key: console.anthropic.com → API keys → Create key.",
    "telegram_bot_token": "Telegram bot token: message @BotFather on Telegram → /newbot.",
    "telegram_group_id": "Telegram group ID: run `nbo setup`, which finds it for you.",
    "notion_api_key": "Notion key: notion.so/my-integrations → New integration → copy the secret.",
    "notion_database_id": "Notion database: run `nbo setup` and paste the database's link.",
}


class Secrets(BaseSettings):
    """Private keys. Every field is optional here; `require()` checks what a command needs."""

    model_config = SettingsConfigDict(extra="ignore", env_file_encoding="utf-8")

    anthropic_api_key: SecretStr | None = None
    telegram_bot_token: SecretStr | None = None
    telegram_group_id: str | None = None
    notion_api_key: SecretStr | None = None
    notion_database_id: str | None = None

    @field_validator("*", mode="before")
    @classmethod
    def _blank_is_missing(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value.strip() if isinstance(value, str) else value

    def get(self, name: str) -> str | None:
        value = getattr(self, name)
        if isinstance(value, SecretStr):
            return value.get_secret_value()
        return value

    def missing(self, *names: str) -> list[str]:
        return [name for name in names if not self.get(name)]

    def require(self, *names: str) -> None:
        """Raise a friendly ConfigError listing every missing secret."""
        missing = self.missing(*names)
        if missing:
            lines = "\n".join(f"• {SECRET_HELP.get(name, name)}" for name in missing)
            raise ConfigError(
                f"Some private keys are missing:\n{lines}",
                hint="Run `nbo setup` to add them.",
            )


def load_secrets(paths: Paths) -> Secrets:
    """Read .env (environment variables of the same name take priority)."""
    secrets = Secrets(_env_file=paths.env_file if paths.env_file.exists() else None)
    for name in SECRET_HELP:
        register_secret(secrets.get(name))
    return secrets


# ── Everyday options (config.yaml) ────────────────────────────────────────────


def _default_days() -> list[Weekday]:
    return ["mon", "thu"]


class ScheduleConfig(BaseModel):
    days: list[Weekday] = Field(default_factory=_default_days, min_length=1)
    time: str = "06:00"

    @field_validator("days", mode="before")
    @classmethod
    def _lowercase_days(cls, value: object) -> object:
        if isinstance(value, list):
            return [str(day).strip().lower()[:3] for day in value]
        return value

    @field_validator("time")
    @classmethod
    def _valid_time(cls, value: str) -> str:
        match = re.fullmatch(r"(\d{1,2}):(\d{2})", value.strip())
        if not match or int(match[1]) > 23 or int(match[2]) > 59:
            raise ValueError("use 24-hour time like 06:00 or 18:30")
        return f"{int(match[1]):02d}:{match[2]}"

    @property
    def hour(self) -> int:
        return int(self.time[:2])

    @property
    def minute(self) -> int:
        return int(self.time[3:])


class AIConfig(BaseModel):
    model: str = "claude-sonnet-5-5"
    monthly_budget_usd: float = Field(18.0, ge=0)
    confidence_threshold: float = Field(0.75, ge=0, le=1)


class PipelineConfig(BaseModel):
    workers: int = Field(2, ge=1, le=8)
    max_attempts: int = Field(3, ge=1, le=10)
    request_timeout_seconds: int = Field(30, ge=5, le=300)
    max_download_mb: int = Field(20, ge=1, le=200)


def _default_sources() -> list[str]:
    return ["rss", "web"]


class PluginsConfig(BaseModel):
    sources: list[str] = Field(default_factory=_default_sources)
    extractors: list[str] = Field(default_factory=list)
    sinks: list[str] = Field(default_factory=lambda: ["jsonl"])
    renderers: list[str] = Field(default_factory=list)
    notifiers: list[str] = Field(default_factory=lambda: ["console"])


DEFAULT_COLUMNS: dict[str, str] = {
    "title": "Name",
    "date": "Date",
    "start": "Start date and time",
    "end": "End date and time",
    "organizer": "Organizer",
    "lineup": "Lineup",
    "media": "Media",
    "source_link": "Source Link",
    "ticket_links": "Ticket links",
    "starting_price": "Starting Ticket Price",
    "about": "About",
    "venue": "Venue",
    "area": "Area",
    "category": "Category",
    "status": "Status",
    "confidence": "Confidence",
    "event_id": "Event ID",
    "platform": "Platform",
}


class NotionConfig(BaseModel):
    api_version: str = "2022-06-28"
    columns: dict[str, str] = Field(default_factory=lambda: dict(DEFAULT_COLUMNS))

    @field_validator("columns")
    @classmethod
    def _fill_missing_columns(cls, value: dict[str, str]) -> dict[str, str]:
        unknown = set(value) - set(DEFAULT_COLUMNS)
        if unknown:
            raise ValueError(
                f"unknown field(s) {sorted(unknown)}; allowed: {sorted(DEFAULT_COLUMNS)}"
            )
        return {**DEFAULT_COLUMNS, **{k: str(v) for k, v in value.items()}}


class TelegramConfig(BaseModel):
    #: How the bot answers in the team group: emoji reactions, short messages, or nothing.
    #: In private chats it always replies with a message.
    reply_in_group: Literal["reactions", "messages", "silent"] = "reactions"
    #: Accept private messages from members of the team group.
    allow_private_messages: bool = True


class WebsiteConfig(BaseModel):
    """A page to watch. With follow_links, links on it (e.g. event pages) become leads."""

    url: str
    follow_links: bool = False
    max_links: int = Field(15, ge=1, le=100)
    #: Only follow links whose address contains this text (e.g. "/events/").
    link_contains: str | None = None

    @field_validator("url")
    @classmethod
    def _http_url(cls, value: str) -> str:
        value = value.strip()
        if not re.match(r"https?://", value):
            raise ValueError(f"'{value}' should start with https://")
        return value


class AppConfig(BaseModel):
    timezone: str = "Africa/Nairobi"
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)
    ai: AIConfig = Field(default_factory=AIConfig)
    pipeline: PipelineConfig = Field(default_factory=PipelineConfig)
    plugins: PluginsConfig = Field(default_factory=PluginsConfig)
    notion: NotionConfig = Field(default_factory=NotionConfig)
    telegram: TelegramConfig = Field(default_factory=TelegramConfig)
    rss_feeds: list[str] = Field(default_factory=list)
    #: RSS items older than this are skipped (old news is rarely about upcoming events).
    rss_max_age_days: int = Field(21, ge=1, le=365)
    websites: list[WebsiteConfig] = Field(default_factory=list)

    @field_validator("rss_feeds", mode="before")
    @classmethod
    def _feeds_list(cls, value: object) -> object:
        return [] if value is None else value

    @field_validator("websites", mode="before")
    @classmethod
    def _website_strings(cls, value: object) -> object:
        """Each website can be just a link, or a link with options."""
        if value is None:
            return []
        if isinstance(value, list):
            return [{"url": item} if isinstance(item, str) else item for item in value]
        return value

    @field_validator("timezone")
    @classmethod
    def _valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"'{value}' is not a known timezone (try Africa/Nairobi)") from exc
        return value

    @cached_property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


def default_config_text() -> str:
    return resources.files("nbo.resources").joinpath("config.default.yaml").read_text("utf-8")


def write_default_config(path: Path) -> None:
    path.write_text(default_config_text(), encoding="utf-8")


def _describe_validation_error(error: ValidationError) -> str:
    lines = []
    for item in error.errors():
        where = " → ".join(str(part) for part in item["loc"]) or "(top level)"
        message = str(item["msg"]).removeprefix("Value error, ")
        lines.append(f"• {where}: {message}")
    return "\n".join(lines)


def load_config(paths: Paths) -> AppConfig:
    """Read config.yaml. A missing file means 'use the defaults'."""
    if not paths.config_file.exists():
        return AppConfig()
    try:
        raw = yaml.safe_load(paths.config_file.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        line = getattr(getattr(exc, "problem_mark", None), "line", None)
        where = f" near line {line + 1}" if line is not None else ""
        raise ConfigError(
            f"config.yaml could not be read{where}.",
            hint="Check the indentation (spaces, not tabs) and that every ':' has a space "
            "after it.",
        ) from exc
    if not isinstance(raw, dict):
        raise ConfigError("config.yaml should contain settings like `timezone: Africa/Nairobi`.")
    try:
        return AppConfig.model_validate(raw)
    except ValidationError as exc:
        raise ConfigError(
            f"config.yaml has settings that need fixing:\n{_describe_validation_error(exc)}",
            hint="Fix the lines listed above, then run `nbo doctor`.",
        ) from exc


class Settings:
    """Everything a command needs: paths, config.yaml and the .env secrets."""

    def __init__(self, paths: Paths, config: AppConfig, secrets: Secrets) -> None:
        self.paths = paths
        self.config = config
        self.secrets = secrets

    @classmethod
    def load(cls, paths: Paths | None = None) -> Settings:
        paths = paths or get_paths()
        return cls(paths, load_config(paths), load_secrets(paths))
