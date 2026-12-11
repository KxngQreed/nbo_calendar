"""Telegram and Notion clients, tested with fake HTTP responses (no real network)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from nbo.core.errors import ServiceError
from nbo.utils import services
from nbo.utils.services import NotionAPI, TelegramAPI, find_group_chats, parse_notion_id

TOKEN = "123456789:AAH-abcdefghijklmnopqrstuvwxyz012345"


def fake_response(status: int, body: Any) -> httpx.Response:
    return httpx.Response(status, json=body, request=httpx.Request("GET", "https://x"))


# ── Notion IDs ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "text",
    [
        "https://www.notion.so/myteam/Events-1a2b3c4d5e6f47a8b9c0d1e2f3a4b5c6?v=99999999999999999999999999999999",
        "https://www.notion.so/1a2b3c4d5e6f47a8b9c0d1e2f3a4b5c6",
        "1a2b3c4d-5e6f-47a8-b9c0-d1e2f3a4b5c6",
        "  1a2b3c4d5e6f47a8b9c0d1e2f3a4b5c6  ",
    ],
)
def test_parse_notion_id_ignores_the_view_id(text: str) -> None:
    assert parse_notion_id(text) == "1a2b3c4d-5e6f-47a8-b9c0-d1e2f3a4b5c6"


def test_parse_notion_id_rejects_junk() -> None:
    assert parse_notion_id("https://www.notion.so/myteam/Events") is None


# ── Telegram ──────────────────────────────────────────────────────────────────


def test_network_error_never_reveals_the_token(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(url: str, **_: Any) -> httpx.Response:
        raise httpx.ConnectError(f"failed to connect to {url}")

    monkeypatch.setattr(services.httpx, "post", boom)
    with pytest.raises(ServiceError) as exc:
        TelegramAPI(TOKEN).call("getMe")
    assert TOKEN not in exc.value.message
    assert TOKEN not in (exc.value.hint or "")


def test_bad_token_gets_a_helpful_message(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(services.httpx, "post", lambda url, **_: fake_response(
        401, {"ok": False, "error_code": 401, "description": "Unauthorized"}))
    with pytest.raises(ServiceError, match="rejected the bot token") as exc:
        TelegramAPI(TOKEN).call("getMe")
    assert exc.value.hint and "BotFather" in exc.value.hint


def test_successful_call_returns_result(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(services.httpx, "post", lambda url, **_: fake_response(
        200, {"ok": True, "result": {"username": "liveinnbo_bot"}}))
    assert TelegramAPI(TOKEN).call("getMe") == {"username": "liveinnbo_bot"}


def test_find_group_chats() -> None:
    updates = [
        {"message": {"chat": {"id": 5, "type": "private"}}},
        {"my_chat_member": {"chat": {"id": -100, "type": "group", "title": "Team"}}},
        {"message": {"chat": {"id": -100, "type": "group", "title": "Team"}}},
        {"message": {"chat": {"id": -200, "type": "group", "title": "Old"},
                     "migrate_to_chat_id": -1009}},
    ]
    chats = find_group_chats(updates)
    assert [(chat.id, chat.title) for chat in chats] == [("-100", "Team"), ("-1009", "Old")]


# ── Notion ────────────────────────────────────────────────────────────────────


def test_database_schema_old_api_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    body = {"title": [{"plain_text": "Events"}],
            "properties": {"Name": {"type": "title"}, "Date": {"type": "date"}}}
    monkeypatch.setattr(services.httpx, "request", lambda *a, **k: fake_response(200, body))
    schema = NotionAPI("secret_x").database_schema("db")
    assert schema.title == "Events"
    assert schema.properties == {"Name": "title", "Date": "date"}


def test_database_schema_new_data_source_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    def respond(method: str, url: str, **_: Any) -> httpx.Response:
        if "/data_sources/" in url:
            return fake_response(200, {"properties": {"Name": {"type": "title"}}})
        return fake_response(200, {"title": [{"plain_text": "Events"}],
                                   "data_sources": [{"id": "ds1"}]})

    monkeypatch.setattr(services.httpx, "request", respond)
    assert NotionAPI("secret_x").database_schema("db").properties == {"Name": "title"}


def test_unshared_database_explains_connections(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(services.httpx, "request", lambda *a, **k: fake_response(
        404, {"code": "object_not_found", "message": "Could not find database"}))
    with pytest.raises(ServiceError) as exc:
        NotionAPI("secret_x").database_schema("db")
    assert exc.value.hint and "Connections" in exc.value.hint
