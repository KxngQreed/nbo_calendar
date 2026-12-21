"""Health checks shared by `nbo doctor` and `nbo setup`.

Each check returns a CheckResult: what was checked, whether it passed, and what to do if not.
Checks never raise; a crash inside one becomes a failed result.
"""

from __future__ import annotations

import difflib
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from zoneinfo import ZoneInfo

import httpx
from loguru import logger

from nbo.core.errors import NboError
from nbo.core.registry import PLUGIN_KINDS, validate_enabled
from nbo.core.settings import Settings
from nbo.utils.masking import mask
from nbo.utils.services import (
    NotionAPI,
    NotionSchema,
    TelegramAPI,
    check_anthropic,
)


class Status(StrEnum):
    OK = "ok"
    WARN = "warn"
    FAIL = "fail"
    SKIP = "skip"


@dataclass
class CheckResult:
    name: str
    status: Status
    detail: str = ""
    fix: str | None = None


def _guard(name: str, check: Callable[[], CheckResult]) -> CheckResult:
    """Run a check; turn any error into a failed result instead of a crash."""
    try:
        return check()
    except NboError as exc:
        return CheckResult(name, Status.FAIL, exc.message, exc.hint)
    except Exception as exc:
        logger.exception("Health check '{}' crashed", name)
        return CheckResult(name, Status.FAIL, f"Unexpected problem: {mask(type(exc).__name__)}",
                           "See the log file for details.")


# ── individual checks ─────────────────────────────────────────────────────────


def check_files(settings: Settings) -> CheckResult:
    paths = settings.paths
    if not paths.config_file.exists():
        return CheckResult("Settings files", Status.WARN, f"No config.yaml in {paths.home}",
                           "Run `nbo setup` to create it (defaults are used until then).")
    if not paths.env_file.exists():
        return CheckResult("Settings files", Status.WARN, "No .env file with private keys yet",
                           "Run `nbo setup`.")
    return CheckResult("Settings files", Status.OK, f"config.yaml and .env in {paths.home}")


def check_python() -> CheckResult:
    version = ".".join(map(str, sys.version_info[:3]))
    if sys.version_info < (3, 11):  # noqa: UP036  (clear message if run with old Python)
        return CheckResult("Python", Status.FAIL, f"Python {version} is too old",
                           "Install Python 3.11 or newer from python.org.")
    try:
        ZoneInfo("Africa/Nairobi")
    except Exception:
        return CheckResult("Python", Status.FAIL, "Timezone data is missing",
                           "Run `pip install tzdata`.")
    return CheckResult("Python", Status.OK, f"Python {version}, Nairobi timezone available")


def check_storage(settings: Settings) -> CheckResult:
    from nbo.storage.db import Store

    def run() -> CheckResult:
        settings.paths.ensure()
        store = Store(settings.paths.database)
        store.set_meta("doctor_check", "ok")
        probe = settings.paths.logs_dir / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return CheckResult("Database and logs", Status.OK, str(settings.paths.database))

    return _guard("Database and logs", run)


def check_plugins(settings: Settings) -> CheckResult:
    enabled = {kind: getattr(settings.config.plugins, kind) for kind in PLUGIN_KINDS}
    problems = validate_enabled(enabled)
    if problems:
        return CheckResult("Plugins", Status.FAIL, "\n".join(problems),
                           "Fix the names under `plugins:` in config.yaml.")
    switched_on = sum(len(names) for names in enabled.values())
    return CheckResult("Plugins", Status.OK, f"{switched_on} switched on")


def check_internet(timeout: float = 10) -> CheckResult:
    try:
        httpx.head("https://api.telegram.org", timeout=timeout)
    except httpx.HTTPError:
        return CheckResult("Internet", Status.FAIL, "Couldn't reach the internet "
                           "(tried api.telegram.org)",
                           "Check Wi-Fi or mobile data, then run `nbo doctor` again.")
    return CheckResult("Internet", Status.OK, "Connected")


def check_anthropic_key(settings: Settings) -> CheckResult:
    name = "Anthropic (AI)"
    key = settings.secrets.get("anthropic_api_key")
    if not key:
        return CheckResult(name, Status.FAIL, "No API key", "Run `nbo setup`.")
    model = settings.config.ai.model

    def run() -> CheckResult:
        display = check_anthropic(key, model, settings.config.pipeline.request_timeout_seconds)
        return CheckResult(name, Status.OK, f"Key works; model {model} ({display})")

    return _guard(name, run)


def check_telegram_bot(settings: Settings) -> CheckResult:
    name = "Telegram bot"
    token = settings.secrets.get("telegram_bot_token")
    if not token:
        return CheckResult(name, Status.FAIL, "No bot token", "Run `nbo setup`.")

    def run() -> CheckResult:
        me = TelegramAPI(token, settings.config.pipeline.request_timeout_seconds).call("getMe")
        username = f"@{me.get('username', '?')}"
        if not me.get("can_read_all_group_messages"):
            return CheckResult(
                name, Status.WARN,
                f"{username} works, but it can only see /commands in groups",
                "In Telegram, message @BotFather → /setprivacy → choose your bot → Disable. "
                "(Or make the bot an admin of the group.)",
            )
        return CheckResult(name, Status.OK, f"{username} works and can read group messages")

    return _guard(name, run)


def check_telegram_group(settings: Settings) -> CheckResult:
    name = "Telegram team group"
    token = settings.secrets.get("telegram_bot_token")
    group_id = settings.secrets.get("telegram_group_id")
    if not token:
        return CheckResult(name, Status.SKIP, "Needs the bot token first")
    if not group_id:
        return CheckResult(name, Status.FAIL, "No team group chosen",
                           "Run `nbo setup` (it finds the group for you).")

    def run() -> CheckResult:
        api = TelegramAPI(token, settings.config.pipeline.request_timeout_seconds)
        chat = api.call("getChat", chat_id=group_id)
        me = api.call("getMe")
        member = api.call("getChatMember", chat_id=group_id, user_id=me["id"])
        if member.get("status") in {"left", "kicked"}:
            return CheckResult(name, Status.FAIL, "The bot is no longer in the group",
                               "Add the bot to the team group again.")
        count = api.call("getChatMemberCount", chat_id=group_id)
        return CheckResult(name, Status.OK, f"“{chat.get('title', group_id)}” ({count} members)")

    return _guard(name, run)


def check_listener(settings: Settings) -> CheckResult:
    name = "Telegram listener"
    if settings.secrets.missing("telegram_bot_token", "telegram_group_id"):
        return CheckResult(name, Status.SKIP, "Needs the Telegram bot and group first")

    def run() -> CheckResult:
        from nbo.listener import control

        listener = control.state(settings)
        if not listener.running:
            return CheckResult(name, Status.WARN, "Not running, so bot messages aren't saved",
                               "Run `nbo listener start`.")
        if listener.stale:
            return CheckResult(name, Status.WARN, "Running, but not reaching Telegram",
                               "Check the internet, or run `nbo listener restart`.")
        return CheckResult(name, Status.OK, "Running")

    return _guard(name, run)


def fetch_notion_schema(settings: Settings) -> NotionSchema:
    settings.secrets.require("notion_api_key", "notion_database_id")
    api = NotionAPI(
        settings.secrets.get("notion_api_key") or "",
        settings.config.notion.api_version,
        settings.config.pipeline.request_timeout_seconds,
    )
    return api.database_schema(settings.secrets.get("notion_database_id") or "")


# ── Notion column mapping ─────────────────────────────────────────────────────

#: Column types each field can use. The first type is the recommended one.
EXPECTED_TYPES: dict[str, tuple[str, ...]] = {
    "title": ("title",),
    "date": ("date",),
    "start": ("date",),
    "end": ("date",),
    "organizer": ("rich_text", "select"),
    "lineup": ("multi_select", "rich_text"),
    "media": ("files",),
    "source_link": ("url", "rich_text"),
    "ticket_links": ("url", "rich_text"),
    "starting_price": ("number", "rich_text"),
    "about": ("rich_text",),
    "venue": ("rich_text", "select"),
    "area": ("select", "multi_select", "rich_text"),
    "category": ("select", "multi_select"),
    "status": ("select", "status"),
    "confidence": ("number",),
    "event_id": ("rich_text",),
    "platform": ("select", "rich_text"),
}

#: Columns the pipeline adds itself (Phase 4). Missing ones are expected, not errors.
PIPELINE_COLUMNS = {"venue", "area", "category", "status", "confidence", "event_id", "platform"}

#: Columns that are nice to have but not needed: the Date column can hold start and end times.
OPTIONAL_COLUMNS = {"start", "end"}

TYPE_LABELS = {
    "title": "Title", "date": "Date", "rich_text": "Text", "select": "Select",
    "multi_select": "Multi-select", "files": "Files & media", "url": "URL",
    "number": "Number", "status": "Status", "checkbox": "Checkbox", "people": "Person",
}


class ColumnState(StrEnum):
    OK = "ok"
    WRONG_TYPE = "wrong_type"
    MISSING = "missing"
    TO_ADD = "to_add"
    OPTIONAL = "optional"


@dataclass
class ColumnCheck:
    field: str
    column: str
    state: ColumnState
    actual_type: str | None
    expected: tuple[str, ...]
    note: str = ""
    #: A column in the database that is probably the one meant, when `column` wasn't found.
    suggestion: str | None = None


@dataclass
class ColumnReport:
    database_title: str
    rows: list[ColumnCheck] = field(default_factory=list)
    #: Database columns not matched to any field (name → Notion type).
    unused: dict[str, str] = field(default_factory=dict)

    @property
    def problems(self) -> list[ColumnCheck]:
        return [row for row in self.rows if row.state in {ColumnState.MISSING,
                                                           ColumnState.WRONG_TYPE}]

    @property
    def suggestions(self) -> dict[str, str]:
        """field → suggested column, for every field whose configured column wasn't found."""
        return {row.field: row.suggestion for row in self.rows if row.suggestion}

    @property
    def detected_title_column(self) -> str | None:
        return self.suggestions.get("title")


def label(notion_type: str | None) -> str:
    return TYPE_LABELS.get(notion_type or "", notion_type or "—")


#: Other names people often give each column (compared ignoring case, spaces and punctuation).
SYNONYMS: dict[str, tuple[str, ...]] = {
    "title": ("name", "event", "event name", "title"),
    "date": ("date", "event date", "when"),
    "start": ("start", "start date", "start time", "starts", "start date time", "from"),
    "end": ("end", "end date", "end time", "ends", "end date time", "until", "to"),
    "organizer": ("organiser", "organizer", "organised by", "organized by", "host", "promoter"),
    "lineup": ("line up", "line-up", "artists", "performers", "acts", "djs"),
    "media": ("media", "poster", "posters", "images", "files", "flyer"),
    "source_link": ("source", "source url", "link", "url", "reel link", "post link", "original"),
    "ticket_links": ("ticket link", "tickets", "ticket url", "tickets link", "buy tickets"),
    "starting_price": ("price", "ticket price", "tickets price", "starting price", "cost",
                       "entry", "entry fee", "fee", "charges"),
    "about": ("description", "about", "details", "summary", "info", "notes"),
    "venue": ("venue", "place", "location name"),
    "area": ("area", "location", "neighbourhood", "neighborhood", "city"),
    "category": ("category", "type", "genre", "tags"),
    "status": ("status", "stage", "state"),
    "confidence": ("confidence", "score"),
    "event_id": ("event id", "id"),
    "platform": ("platform", "source platform"),
}


def _norm(name: str) -> str:
    """'Start Date & Time' and 'start date and time' → 'startdatetime'."""
    name = name.lower().replace("&", " and ")
    words = re.findall(r"[a-z0-9]+", name)
    return "".join(word for word in words if word not in {"and", "the", "of"})


def _suggest(field_name: str, configured: str, candidates: dict[str, str]) -> str | None:
    """Pick the unused database column most likely meant for this field."""
    if not candidates:
        return None
    expected = EXPECTED_TYPES[field_name]
    by_norm: dict[str, list[str]] = {}
    for name in candidates:
        by_norm.setdefault(_norm(name), []).append(name)

    def best(names: list[str]) -> str:
        right_type = [name for name in names if candidates[name] in expected]
        return (right_type or names)[0]

    # 1. Same name apart from case, spaces or punctuation.
    if _norm(configured) in by_norm:
        return best(by_norm[_norm(configured)])
    # 2. A common alternative name.
    for synonym in SYNONYMS.get(field_name, ()):
        if _norm(synonym) in by_norm:
            return best(by_norm[_norm(synonym)])
    # 3. A close spelling, only if the type also fits (avoids wild guesses).
    close = difflib.get_close_matches(_norm(configured), list(by_norm), n=3, cutoff=0.8)
    for match in close:
        names = [name for name in by_norm[match] if candidates[name] in expected]
        if names:
            return names[0]
    return None


def compare_columns(schema: NotionSchema, columns: dict[str, str]) -> ColumnReport:
    """Compare the database's columns with the mapping in config.yaml.

    Columns that exist under the configured name are checked for the right type. For the
    rest, a likely match among the database's other columns is suggested.
    """
    report = ColumnReport(schema.title)
    used = {columns[f] for f in EXPECTED_TYPES if columns[f] in schema.properties}
    unused = {name: kind for name, kind in schema.properties.items() if name not in used}

    for field_name, expected in EXPECTED_TYPES.items():
        column = columns[field_name]
        actual = schema.properties.get(column)
        if actual is None:
            if field_name == "title":
                titles = [name for name, kind in unused.items() if kind == "title"]
                suggestion = titles[0] if titles else None
            else:
                suggestion = _suggest(field_name, column, unused)
            if field_name in PIPELINE_COLUMNS:
                state = ColumnState.TO_ADD
            elif field_name in OPTIONAL_COLUMNS:
                state = ColumnState.OPTIONAL
            else:
                state = ColumnState.MISSING
            if suggestion:
                kind = unused.pop(suggestion)
                note = f"Did you mean “{suggestion}” ({label(kind)})?"
                if kind not in expected:
                    options = " or ".join(label(k) for k in expected)
                    note += f" It would need to be {options}."
            elif state is ColumnState.TO_ADD:
                note = "Will be added in a later update"
            elif state is ColumnState.OPTIONAL:
                note = "Not needed: the Date column holds start and end times"
            else:
                note = "Not found in your database"
            report.rows.append(ColumnCheck(field_name, column, state, None, expected, note,
                                           suggestion))
        elif actual not in expected:
            options = " or ".join(label(kind) for kind in expected)
            report.rows.append(ColumnCheck(
                field_name, column, ColumnState.WRONG_TYPE, actual, expected,
                f"Change this column's type to {options}.",
            ))
        else:
            note = ""
            if field_name == "ticket_links" and actual == "url":
                note = "Holds one link; use Text to store several."
            elif field_name == "starting_price" and actual == "rich_text":
                note = "Text works (e.g. “KES 1,000”); Number would allow sorting by price."
            report.rows.append(ColumnCheck(field_name, column, ColumnState.OK, actual, expected,
                                           note))
    report.unused = unused
    return report


def check_notion(settings: Settings) -> tuple[CheckResult, ColumnReport | None]:
    name = "Notion database"
    missing = settings.secrets.missing("notion_api_key", "notion_database_id")
    if missing:
        return CheckResult(name, Status.FAIL, "Notion key or database not set",
                           "Run `nbo setup`."), None
    try:
        schema = fetch_notion_schema(settings)
    except NboError as exc:
        return CheckResult(name, Status.FAIL, exc.message, exc.hint), None
    except Exception as exc:
        logger.exception("Notion check crashed")
        return CheckResult(name, Status.FAIL, f"Unexpected problem: {type(exc).__name__}",
                           "See the log file for details."), None
    report = compare_columns(schema, settings.config.notion.columns)
    if report.problems:
        return CheckResult(
            name, Status.WARN,
            f"“{schema.title}”: {len(report.problems)} column(s) need attention",
            "See the column table below.",
        ), report
    return CheckResult(name, Status.OK, f"“{schema.title}”: columns look right"), report


def run_all(
    settings: Settings, online: bool = True
) -> tuple[list[CheckResult], ColumnReport | None]:
    """Every check, in the order they're shown. `online=False` skips network checks."""
    results = [
        check_files(settings),
        check_python(),
        check_storage(settings),
        check_plugins(settings),
    ]
    results += plugin_checks(settings)
    results.append(check_listener(settings))
    report = None
    if online:
        internet = check_internet()
        results.append(internet)
        if internet.status is Status.OK:
            results += [
                check_anthropic_key(settings),
                check_telegram_bot(settings),
                check_telegram_group(settings),
            ]
            notion_result, report = check_notion(settings)
            results.append(notion_result)
        else:
            for name in ("Anthropic (AI)", "Telegram bot", "Telegram team group",
                         "Notion database"):
                results.append(CheckResult(name, Status.SKIP, "Needs an internet connection"))
    return results, report


def plugin_checks(settings: Settings) -> list[CheckResult]:
    """Run the extra checks each switched-on plugin provides."""
    from nbo.core.registry import PluginContext, load_enabled
    from nbo.storage.db import Store

    if validate_enabled({k: getattr(settings.config.plugins, k) for k in PLUGIN_KINDS}):
        return []  # check_plugins already reports bad names
    results: list[CheckResult] = []
    try:
        ctx = PluginContext(settings, Store(settings.paths.database), dry_run=True)
    except Exception:
        return []  # check_storage already reports database problems
    for kind in PLUGIN_KINDS:
        for plugin in load_enabled(kind, ctx):
            try:
                results += plugin.health_checks()
            except Exception:
                logger.exception("Plugin '{}' self-check crashed", plugin.name)
                results.append(CheckResult(f"Plugin {plugin.name}", Status.FAIL,
                                           "Its self-check crashed", "See the log file."))
    return results
