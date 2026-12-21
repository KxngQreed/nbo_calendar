"""Small, safe clients for Telegram, Notion and Anthropic.

Every failure becomes a ServiceError with a masked, plain-English message. Raw exception
text is never passed on, because HTTP errors include URLs and Telegram URLs contain the token.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import anthropic
import httpx
from loguru import logger

from nbo.core.errors import ServiceError
from nbo.utils.masking import mask

# ── Telegram ──────────────────────────────────────────────────────────────────


class ModelNotFoundError(ServiceError):
    """The API key works, but the configured model name doesn't exist."""


class TelegramNetworkError(ServiceError):
    """Telegram couldn't be reached (no internet, timeout). Worth retrying later."""


class TelegramAuthError(ServiceError):
    """The bot token was rejected. Retrying won't help."""


class TelegramConflictError(ServiceError):
    """Another program (or a webhook) is already receiving this bot's messages."""


class FileTooLargeError(ServiceError):
    """A file is bigger than the download limit."""


class TelegramAPI:
    BASE = "https://api.telegram.org"

    def __init__(self, token: str, timeout: float = 30) -> None:
        self._token = token
        self._timeout = timeout

    def call(self, method: str, *, http_timeout: float | None = None, **params: Any) -> Any:
        """Call a Bot API method. `http_timeout` overrides the default (for long polling)."""
        url = f"{self.BASE}/bot{self._token}/{method}"
        try:
            response = httpx.post(url, json=params, timeout=http_timeout or self._timeout)
        except httpx.HTTPError as exc:
            logger.warning("Telegram {} failed: {}", method, mask(exc))
            raise TelegramNetworkError(
                "Couldn't reach Telegram.", hint="Check the internet connection and try again."
            ) from None
        try:
            data = response.json()
        except ValueError:
            raise TelegramNetworkError(
                f"Telegram sent an unexpected reply (HTTP {response.status_code})."
            ) from None
        if not data.get("ok"):
            code = data.get("error_code")
            description = mask(data.get("description", "unknown error"))
            logger.warning("Telegram {} error {}: {}", method, code, description)
            if code == 401:
                raise TelegramAuthError(
                    "Telegram rejected the bot token.",
                    hint="Copy the token again from @BotFather (/mybots → your bot → API Token).",
                )
            if code == 409:
                raise TelegramConflictError(
                    "Another program is already receiving this bot's messages.",
                    hint="Stop the other program (or remove its webhook), then try again.",
                )
            if code == 429 or (isinstance(code, int) and code >= 500):
                raise TelegramNetworkError("Telegram is busy right now.",
                                           hint="It will be retried automatically.")
            raise ServiceError(f"Telegram said: {description}")
        return data["result"]

    def download_file(self, file_id: str, destination: Path, max_bytes: int) -> Path:
        """Download a file someone sent the bot. Bots can only fetch files up to 20 MB."""
        info = self.call("getFile", file_id=file_id)
        size = info.get("file_size") or 0
        if size > max_bytes or "file_path" not in info:
            raise FileTooLargeError(f"The file is too big to download ({size / 1e6:.0f} MB).")
        url = f"{self.BASE}/file/bot{self._token}/{info['file_path']}"
        destination.parent.mkdir(parents=True, exist_ok=True)
        partial = destination.with_name(destination.name + ".part")
        try:
            with httpx.stream("GET", url, timeout=max(self._timeout, 60)) as response:
                response.raise_for_status()
                written = 0
                with partial.open("wb") as handle:
                    for chunk in response.iter_bytes():
                        written += len(chunk)
                        if written > max_bytes:
                            raise FileTooLargeError("The file is too big to download.")
                        handle.write(chunk)
            partial.replace(destination)
        except httpx.HTTPError as exc:
            logger.warning("Telegram file download failed: {}", mask(exc))
            raise ServiceError("Couldn't download the file from Telegram.") from None
        finally:
            partial.unlink(missing_ok=True)
        return destination


@dataclass
class TelegramChat:
    id: str
    title: str
    type: str


def find_group_chats(updates: list[dict[str, Any]]) -> list[TelegramChat]:
    """Groups the bot has seen in recent updates (used by setup to find the team group)."""
    chats: dict[str, TelegramChat] = {}
    for update in updates:
        for key in ("message", "edited_message", "my_chat_member", "channel_post"):
            payload = update.get(key) or {}
            chat = payload.get("chat")
            if chat and chat.get("type") in {"group", "supergroup"}:
                # A group upgraded to a "supergroup" gets a new ID; use the new one.
                chat_id = str(payload.get("migrate_to_chat_id") or chat["id"])
                chats[chat_id] = TelegramChat(chat_id, chat.get("title", "(no name)"), chat["type"])
    return list(chats.values())


# ── Notion ────────────────────────────────────────────────────────────────────

_HEX32 = re.compile(r"[0-9a-fA-F]{32}")


def parse_notion_id(text: str) -> str | None:
    """Get a database ID from a pasted Notion link or ID.

    Links look like notion.so/workspace/Events-<32 hex>?v=<32 hex>. The part after ?v= is
    the *view*, not the database, so the query string is ignored.
    """
    cleaned = text.strip().split("?", 1)[0].split("#", 1)[0].replace("-", "")
    matches = _HEX32.findall(cleaned)
    if not matches:
        return None
    raw = matches[-1].lower()
    return f"{raw[:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:]}"


@dataclass
class NotionSchema:
    title: str
    properties: dict[str, str]  # column name → Notion type, e.g. {"Date": "date"}
    url: str | None = None


class NotionAPI:
    BASE = "https://api.notion.com/v1"

    def __init__(self, key: str, api_version: str = "2022-06-28", timeout: float = 30) -> None:
        self._headers = {
            "Authorization": f"Bearer {key}",
            "Notion-Version": api_version,
            "Content-Type": "application/json",
        }
        self._timeout = timeout

    def request(self, method: str, path: str, json: dict[str, Any] | None = None) -> Any:
        try:
            response = httpx.request(
                method, f"{self.BASE}{path}", headers=self._headers, json=json,
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            logger.warning("Notion {} {} failed: {}", method, path, mask(exc))
            raise ServiceError(
                "Couldn't reach Notion.", hint="Check the internet connection and try again."
            ) from None
        if response.status_code < 400:
            return response.json()
        try:
            body = response.json()
        except ValueError:
            body = {}
        code = body.get("code", "")
        logger.warning("Notion error {} {}: {}", response.status_code, code, mask(body))
        if response.status_code == 401:
            raise ServiceError(
                "Notion rejected the integration key.",
                hint="Copy the secret again from notion.so/my-integrations.",
            )
        if response.status_code == 404 or code in {"object_not_found", "restricted_resource"}:
            raise ServiceError(
                "Notion can't find that database, or it isn't shared with your integration.",
                hint="Open the database in Notion → ••• (top right) → Connections → "
                "add your integration. Also check the link is the database itself.",
            )
        if response.status_code == 429:
            raise ServiceError("Notion is busy (too many requests).",
                               hint="Wait a minute and retry.")
        raise ServiceError(f"Notion said: {mask(body.get('message', response.status_code))}")

    def database_schema(self, database_id: str) -> NotionSchema:
        """Column names and types. Works with old and new (data source) Notion API versions."""
        data = self.request("GET", f"/databases/{database_id}")
        properties = data.get("properties")
        if not properties and data.get("data_sources"):
            source_id = data["data_sources"][0]["id"]
            properties = self.request("GET", f"/data_sources/{source_id}").get("properties")
        title = "".join(part.get("plain_text", "") for part in data.get("title", []))
        return NotionSchema(
            title=title or "(untitled database)",
            properties={name: prop.get("type", "?") for name, prop in (properties or {}).items()},
            url=data.get("url"),
        )


# ── Anthropic ─────────────────────────────────────────────────────────────────


def check_anthropic(key: str, model: str, timeout: float = 30) -> str:
    """Confirm the key works and the configured model exists. Returns the model's display name."""
    client = anthropic.Anthropic(api_key=key, timeout=timeout, max_retries=1)
    try:
        info = client.models.retrieve(model)
    except anthropic.AuthenticationError:
        raise ServiceError(
            "Anthropic rejected the API key.",
            hint="Create a new key at console.anthropic.com → API keys.",
        ) from None
    except anthropic.PermissionDeniedError:
        raise ServiceError(
            "This Anthropic key isn't allowed to use the API.",
            hint="Check billing and the key's workspace at console.anthropic.com.",
        ) from None
    except anthropic.NotFoundError:
        raise ModelNotFoundError(
            f"The AI model '{model}' wasn't found.",
            hint="Check `ai → model` in config.yaml (for example claude-sonnet-5-5).",
        ) from None
    except anthropic.APIConnectionError:
        raise ServiceError(
            "Couldn't reach Anthropic.", hint="Check the internet connection and try again."
        ) from None
    except anthropic.APIStatusError as exc:
        logger.warning("Anthropic error {}: {}", exc.status_code, mask(exc))
        raise ServiceError(f"Anthropic returned an error (HTTP {exc.status_code}).") from None
    return info.display_name or info.id
