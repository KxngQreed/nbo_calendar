"""`nbo setup`: a step-by-step wizard that collects, tests and saves each key.

Every value is tested before it is saved, and saved as soon as it passes, so stopping
halfway keeps the progress. Re-running it lets you keep or replace each value.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from pathlib import Path

from dotenv import set_key
from rich.prompt import Confirm, IntPrompt, Prompt

from nbo.cli import ui
from nbo.core.errors import NboError
from nbo.core.health import compare_columns, run_all
from nbo.core.paths import Paths, get_paths
from nbo.core.settings import Settings, load_config, write_default_config
from nbo.utils.masking import preview, register_secret
from nbo.utils.services import (
    ModelNotFoundError,
    NotionAPI,
    TelegramAPI,
    find_group_chats,
    parse_notion_id,
)

ENV_HEADER = (
    "# Live In NBO private keys. Created by `nbo setup`.\n"
    "# Never share this file or upload it anywhere.\n"
)


def save_env(paths: Paths, key: str, value: str) -> None:
    """Write one value to .env, creating the file (readable only by you) if needed."""
    env_file = paths.env_file
    if not env_file.exists():
        env_file.write_text(ENV_HEADER, encoding="utf-8")
        if os.name != "nt":
            env_file.chmod(0o600)
    set_key(str(env_file), key, value, quote_mode="always")
    os.environ.pop(key, None)  # let the saved value win when settings are reloaded


def set_config_column(config_file: Path, field: str, column: str) -> bool:
    """Change one `notion → columns` entry in config.yaml, keeping comments and layout."""
    text = config_file.read_text(encoding="utf-8")
    pattern = re.compile(rf"^(    {re.escape(field)}:[ \t]*).*$", re.MULTILINE)
    new_text, count = pattern.subn(lambda m: m.group(1) + column, text, count=1)
    if count:
        config_file.write_text(new_text, encoding="utf-8")
    return bool(count)


def _ask_and_test(
    prompt: str,
    test: Callable[[str], str],
    *,
    hidden: bool,
    transform: Callable[[str], str | None] = lambda value: value,
) -> str | None:
    """Ask for a value until it passes `test`. Returns None if the user skips."""
    while True:
        if hidden:
            ui.console.print("  [dim]Nothing appears on screen while you paste. That's normal.[/]")
        raw = Prompt.ask(f"  {prompt}", password=hidden, default="", show_default=False).strip()
        if not raw:
            if Confirm.ask("  Skip this step for now?", default=False):
                return None
            continue
        value = transform(raw)
        if value is None:
            ui.fail("That doesn't look right. Please check and paste it again.")
            continue
        try:
            with ui.console.status("  Checking…", spinner="dots"):
                detail = test(value)
        except NboError as exc:
            ui.fail(exc.message)
            if exc.hint:
                ui.hint(exc.hint)
            if not Confirm.ask("  Try again?", default=True):
                return None
            continue
        ui.ok(detail)
        return value


def _keep_existing(name: str, current: str | None, secret: bool = True) -> bool:
    if not current:
        return False
    shown = preview(current) if secret else current
    return Confirm.ask(f"  A {name} is already saved ({shown}). Keep it?", default=True)


# ── steps ─────────────────────────────────────────────────────────────────────


def step_anthropic(paths: Paths, settings: Settings) -> None:
    ui.heading("1 of 5 · Anthropic (the AI that reads posters)")
    if _keep_existing("key", settings.secrets.get("anthropic_api_key")):
        return
    ui.steps([
        "Go to console.anthropic.com and sign in.",
        "Open Settings → API keys → Create key. Name it “Live In NBO”.",
        "Copy the key (it starts with sk-ant-).",
    ])
    model = settings.config.ai.model

    def test(key: str) -> str:
        from nbo.utils.services import check_anthropic

        try:
            return f"Key works (model: {check_anthropic(key, model)})"
        except ModelNotFoundError:
            ui.warn(f"The key works, but the model '{model}' in config.yaml wasn't found.")
            return "Key works (fix `ai → model` in config.yaml later)"

    key = _ask_and_test("Paste the Anthropic key", test, hidden=True)
    if key:
        register_secret(key)
        save_env(paths, "ANTHROPIC_API_KEY", key)


def step_telegram_bot(paths: Paths, settings: Settings) -> str | None:
    ui.heading("2 of 5 · Telegram bot")
    current = settings.secrets.get("telegram_bot_token")
    if _keep_existing("bot token", current):
        return current
    ui.steps([
        "In Telegram, open a chat with @BotFather.",
        "Send /newbot and follow the questions (or /mybots to use an existing bot).",
        "Copy the token it gives you (it looks like 123456789:ABC…).",
    ])

    def test(token: str) -> str:
        me = TelegramAPI(token).call("getMe")
        return f"Connected to @{me.get('username')}"

    token = _ask_and_test("Paste the bot token", test, hidden=True)
    if token:
        register_secret(token)
        save_env(paths, "TELEGRAM_BOT_TOKEN", token)
        me = TelegramAPI(token).call("getMe")
        if not me.get("can_read_all_group_messages"):
            ui.warn("Right now the bot only sees /commands in groups, not links people post.")
            ui.hint("Fix: @BotFather → /setprivacy → choose your bot → Disable.")
    return token


def step_telegram_group(paths: Paths, settings: Settings, token: str | None) -> None:
    ui.heading("3 of 5 · Telegram team group")
    ui.console.print("  Everyone in this group can send things to the bot.")
    if token is None:
        ui.warn("Skipped: the bot token is needed first.")
        return
    if _keep_existing("group", settings.secrets.get("telegram_group_id"), secret=False):
        return
    api = TelegramAPI(token)
    bot_name = "@" + str(api.call("getMe").get("username"))
    ui.steps([
        "Open your team group in Telegram (or create one).",
        f"Add {bot_name} as a member.",
        "Send any message in the group, for example “hello bot”.",
    ])
    while True:
        Prompt.ask("  Press Enter once you've sent the message", default="", show_default=False)
        try:
            with ui.console.status("  Looking for the group…", spinner="dots"):
                chats = find_group_chats(api.call("getUpdates", timeout=0))
        except NboError as exc:
            ui.fail(exc.message)
            if exc.hint:
                ui.hint(exc.hint)
            chats = []
        if chats:
            break
        ui.warn("I can't see a group yet.")
        ui.hint(f"If the bot's privacy mode is on, send /start@{bot_name[1:]} in the group "
                "instead.")
        if not Confirm.ask("  Look again?", default=True):
            return

    if len(chats) == 1:
        chosen = chats[0]
        if not Confirm.ask(f"  Use the group “{chosen.title}”?", default=True):
            return
    else:
        for number, chat in enumerate(chats, start=1):
            ui.console.print(f"  [bold]{number}.[/] {chat.title}")
        choice = IntPrompt.ask("  Which one is the team group?",
                               choices=[str(n) for n in range(1, len(chats) + 1)])
        chosen = chats[choice - 1]
    save_env(paths, "TELEGRAM_GROUP_ID", chosen.id)
    ui.ok(f"Team group set to “{chosen.title}”")


def step_notion_key(paths: Paths, settings: Settings) -> str | None:
    ui.heading("4 of 5 · Notion connection")
    current = settings.secrets.get("notion_api_key")
    if _keep_existing("Notion key", current):
        return current
    ui.steps([
        "Go to notion.so/my-integrations → New integration.",
        "Name it “Live In NBO”, choose your workspace, and save.",
        "Copy the “Internal Integration Secret”.",
    ])
    version = settings.config.notion.api_version

    def test(key: str) -> str:
        me = NotionAPI(key, version).request("GET", "/users/me")
        return f"Connected as “{me.get('name', 'integration')}”"

    key = _ask_and_test("Paste the Notion secret", test, hidden=True)
    if key:
        register_secret(key)
        save_env(paths, "NOTION_API_KEY", key)
    return key


def step_notion_database(paths: Paths, settings: Settings, key: str | None) -> str | None:
    ui.heading("5 of 5 · Notion events database")
    if key is None:
        ui.warn("Skipped: the Notion key is needed first.")
        return None
    current = settings.secrets.get("notion_database_id")
    if _keep_existing("database", current, secret=False):
        return current
    ui.steps([
        "Open the events database in Notion as a full page.",
        "Click ••• (top right) → Connections → add “Live In NBO”.",
        "Click Share → Copy link.",
    ])
    api = NotionAPI(key, settings.config.notion.api_version)

    def test(database_id: str) -> str:
        schema = api.database_schema(database_id)
        return f"Found “{schema.title}” with {len(schema.properties)} columns"

    database_id = _ask_and_test("Paste the database link", test, hidden=False,
                                transform=parse_notion_id)
    if database_id:
        save_env(paths, "NOTION_DATABASE_ID", database_id)
    return database_id


def review_columns(paths: Paths) -> None:
    settings = Settings.load(paths)
    if settings.secrets.missing("notion_api_key", "notion_database_id"):
        return
    ui.heading("Notion columns")
    try:
        schema = NotionAPI(
            settings.secrets.get("notion_api_key") or "", settings.config.notion.api_version
        ).database_schema(settings.secrets.get("notion_database_id") or "")
    except NboError as exc:
        ui.fail(exc.message)
        return
    report = compare_columns(schema, settings.config.notion.columns)
    detected = report.detected_title_column
    if detected:
        use_it = Confirm.ask(f"  Your event name column is “{detected}”. Use it?", default=True)
        if use_it:
            set_config_column(paths.config_file, "title", detected)
            settings = Settings.load(paths)
            report = compare_columns(schema, settings.config.notion.columns)
    ui.console.print(ui.columns_table(report))
    if report.problems:
        ui.hint("Fix the columns marked missing or wrong type in Notion, or change the column "
                "names under `notion → columns` in config.yaml.")
    ui.hint("Columns marked “to add” are created automatically in a later update.")


# ── wizard ────────────────────────────────────────────────────────────────────


def run_setup() -> None:
    paths = get_paths()
    ui.banner("Setup · about 10 minutes")
    ui.console.print(
        "  You'll connect four things: the AI, your Telegram bot and group, and Notion.\n"
        "  Each key is tested before it's saved, and it stays on this computer\n"
        f"  (in the .env file in [bold]{paths.home}[/]).\n"
        "  You can stop at any time and run [bold]nbo setup[/] again later.\n"
    )
    if not Confirm.ask("  Ready to start?", default=True):
        return

    paths.ensure()
    if not paths.config_file.exists():
        write_default_config(paths.config_file)
        ui.ok(f"Created config.yaml in {paths.home}")
    load_config(paths)  # stop early, with a clear message, if config.yaml is broken

    settings = Settings.load(paths)
    step_anthropic(paths, settings)
    token = step_telegram_bot(paths, settings)
    step_telegram_group(paths, settings, token)
    notion_key = step_notion_key(paths, settings)
    step_notion_database(paths, settings, notion_key)
    review_columns(paths)

    ui.heading("Final check")
    with ui.console.status("  Testing everything…", spinner="dots"):
        results, _ = run_all(Settings.load(paths))
    ui.console.print(ui.checks_table(results))
    ui.console.print()
    if any(result.status.value == "fail" for result in results):
        ui.warn("Setup is saved, but some items still need attention (see above).")
        ui.hint("Fix them and run `nbo setup` or `nbo doctor` again.")
    else:
        ui.ok("[bold]You're all set.[/]")
