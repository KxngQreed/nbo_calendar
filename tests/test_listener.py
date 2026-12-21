from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from nbo.core.models import LeadState, Platform
from nbo.core.paths import Paths
from nbo.core.settings import Settings
from nbo.listener.telegram import (
    HEARTBEAT_KEY,
    OFFSET_KEY,
    REFUSAL_TEXT,
    TOO_BIG_TEXT,
    TelegramListener,
    read_message,
)
from nbo.storage.db import Store
from nbo.utils.services import (
    FileTooLargeError,
    ServiceError,
    TelegramConflictError,
    TelegramNetworkError,
)

GROUP = "-100500"
BOT_ID = 999
MEMBER, STRANGER = 11, 22


class FakeTelegram:
    """Records every call; answers like the Bot API would."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.updates: list[list[dict[str, Any]]] = []
        self.members = {MEMBER: "member"}
        self.reactions_work = True
        self.fail_next: dict[str, Exception] = {}

    def call(self, method: str, *, http_timeout: float | None = None, **params: Any) -> Any:
        self.calls.append((method, params))
        if method in self.fail_next:
            raise self.fail_next.pop(method)
        if method == "getMe":
            return {"id": BOT_ID, "username": "nbo_bot", "is_bot": True}
        if method == "getUpdates":
            return self.updates.pop(0) if self.updates else []
        if method == "getChatMember":
            status = self.members.get(params["user_id"])
            if status is None:
                raise ServiceError("Telegram said: Bad Request: user not found")
            return {"status": status}
        if method == "setMessageReaction" and not self.reactions_work:
            raise ServiceError("Telegram said: REACTION_INVALID")
        return True

    def download_file(self, file_id: str, destination: Path, max_bytes: int) -> Path:
        self.calls.append(("download", {"file_id": file_id}))
        if file_id == "huge":
            raise FileTooLargeError("too big")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"image " + file_id.encode())
        return destination

    def sent(self, method: str) -> list[dict[str, Any]]:
        return [params for name, params in self.calls if name == method]


@pytest.fixture
def tg_settings(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:" + "A" * 35)
    monkeypatch.setenv("TELEGRAM_GROUP_ID", GROUP)
    return Settings.load(paths)


@pytest.fixture
def api() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def listener(tg_settings: Settings, store: Store, api: FakeTelegram) -> TelegramListener:
    clock = iter(range(0, 10**9, 1))
    bot = TelegramListener(tg_settings, store, api,  # type: ignore[arg-type]
                           sleep=lambda _: None, clock=lambda: float(next(clock)))
    bot.start()
    return bot


_ids = iter(range(1, 10**6))


def msg(chat: str = GROUP, sender: int = MEMBER, **fields: Any) -> dict[str, Any]:
    chat_type = "private" if not chat.startswith("-") else "supergroup"
    return {
        "update_id": next(_ids),
        "message": {"message_id": next(_ids), "chat": {"id": int(chat), "type": chat_type},
                    "from": {"id": sender, "is_bot": False, "first_name": "Q"}, **fields},
    }


def leads(store: Store) -> list[Any]:
    return store.recent_leads(100)


def test_group_link_is_saved_and_gets_a_thumbs_up(listener: TelegramListener,
                                                   store: Store, api: FakeTelegram) -> None:
    listener.handle_update(msg(text="this weekend https://www.instagram.com/reel/AB1/?igsh=x"))
    [lead] = leads(store)
    assert lead.urls == ["https://instagram.com/p/AB1"]
    assert lead.platform is Platform.INSTAGRAM and lead.source == "telegram"
    assert api.sent("setMessageReaction")[0]["reaction"][0]["emoji"] == "👍"


def test_repeat_gets_ok_hand_and_no_new_lead(listener: TelegramListener, store: Store,
                                             api: FakeTelegram) -> None:
    listener.handle_update(msg(text="https://example.com/gig"))
    listener.handle_update(msg(text="again https://example.com/gig?utm_source=wa"))
    assert len(leads(store)) == 1
    assert [r["reaction"][0]["emoji"] for r in api.sent("setMessageReaction")] == ["👍", "👌"]


def test_group_chatter_is_ignored(listener: TelegramListener, store: Store,
                                  api: FakeTelegram) -> None:
    listener.handle_update(msg(text="Who's going tonight?"))
    assert leads(store) == [] and api.sent("sendMessage") == []


def test_mention_and_add_command_save_text(listener: TelegramListener, store: Store) -> None:
    listener.handle_update(msg(text="@nbo_bot poetry slam at Kuona, Friday 6pm"))
    listener.handle_update(msg(text="/add Jazz brunch Sunday at Mercury Lounge"))
    texts = sorted(lead.text for lead in leads(store))
    assert texts == ["Jazz brunch Sunday at Mercury Lounge", "poetry slam at Kuona, Friday 6pm"]


def test_add_as_reply_saves_the_replied_message(listener: TelegramListener,
                                                store: Store) -> None:
    original = msg(text="Comedy night Thursday at Alliance Française")["message"]
    listener.handle_update(msg(text="/add", reply_to_message=original))
    assert [lead.text for lead in leads(store)] == [original["text"]]


def test_link_list_becomes_one_lead_per_link(listener: TelegramListener, store: Store) -> None:
    listener.handle_update(msg(text="https://a.com/1\nhttps://b.com/2\nhttps://c.com/3"))
    assert len(leads(store)) == 3


def test_hidden_text_links_and_forwards(listener: TelegramListener, store: Store) -> None:
    listener.handle_update(msg(
        text="Tickets here",
        entities=[{"type": "text_link", "offset": 0, "length": 12,
                   "url": "https://tickets.example/e1"}],
        forward_origin={"type": "channel", "chat": {"title": "Nairobi Gigs",
                                                    "username": "nbogigs"}},
    ))
    [lead] = leads(store)
    assert lead.urls == ["https://tickets.example/e1"]
    assert "Forwarded from Nairobi Gigs (@nbogigs)" in lead.text


def test_photo_is_downloaded(listener: TelegramListener, store: Store, api: FakeTelegram,
                             paths: Paths) -> None:
    photo = [{"file_id": "small", "file_unique_id": "u-small", "file_size": 10},
             {"file_id": "big", "file_unique_id": "u-big", "file_size": 1000}]
    listener.handle_update(msg(photo=photo, caption="Poster for Saturday"))
    [lead] = leads(store)
    assert lead.file_fingerprints == ["u-big"] and lead.text == "Poster for Saturday"
    stored = Path(lead.file_paths[0])
    assert stored.is_file() and stored.name == "u-big.jpg"
    assert paths.media_dir in stored.parents
    assert api.sent("download") == [{"file_id": "big"}]
    # The same poster again isn't downloaded again.
    listener.handle_update(msg(photo=photo))
    assert len(api.sent("download")) == 1 and len(leads(store)) == 1


def test_album_photos_become_one_lead(listener: TelegramListener, store: Store) -> None:
    for n in range(3):
        listener.handle_update(msg(
            media_group_id="alb1", caption="Lineup" if n == 0 else None,
            photo=[{"file_id": f"f{n}", "file_unique_id": f"u{n}", "file_size": 5}]))
    [lead] = leads(store)
    assert len(lead.file_paths) == 3 and lead.file_fingerprints == ["u0", "u1", "u2"]
    assert lead.text == "Lineup"


def test_too_big_file_asks_for_a_link(listener: TelegramListener, store: Store,
                                      api: FakeTelegram) -> None:
    listener.handle_update(msg(video={"file_id": "v", "file_unique_id": "uv",
                                      "file_size": 80 * 1024 * 1024}))
    assert leads(store) == []
    assert api.sent("sendMessage")[0]["text"] == TOO_BIG_TEXT


def test_too_big_file_with_a_link_still_saves_the_link(listener: TelegramListener,
                                                       store: Store) -> None:
    listener.handle_update(msg(caption="https://example.com/fest",
                               video={"file_id": "huge", "file_unique_id": "uh"}))
    [lead] = leads(store)
    assert lead.urls == ["https://example.com/fest"] and lead.file_paths == []


def test_private_message_from_member(listener: TelegramListener, store: Store,
                                     api: FakeTelegram) -> None:
    listener.handle_update(msg(chat=str(MEMBER), text="Sunset rooftop party, Westlands, Sat"))
    assert len(leads(store)) == 1
    assert "Saved" in api.sent("sendMessage")[0]["text"]  # private chats get words


def test_private_message_from_stranger_is_refused_once(listener: TelegramListener,
                                                       store: Store, api: FakeTelegram) -> None:
    for _ in range(3):
        listener.handle_update(msg(chat=str(STRANGER), sender=STRANGER,
                                   text="https://example.com/spam"))
    assert leads(store) == []
    assert [m["text"] for m in api.sent("sendMessage")] == [REFUSAL_TEXT]


def test_membership_is_cached(listener: TelegramListener, api: FakeTelegram) -> None:
    for _ in range(3):
        listener.handle_update(msg(chat=str(MEMBER), text="/help"))
    assert len(api.sent("getChatMember")) == 1


def test_left_member_is_refused(listener: TelegramListener, api: FakeTelegram,
                                store: Store) -> None:
    api.members[33] = "left"
    listener.handle_update(msg(chat="33", sender=33, text="https://example.com/x"))
    assert leads(store) == []


def test_other_groups_and_bots_are_ignored(listener: TelegramListener, store: Store) -> None:
    listener.handle_update(msg(chat="-100777", text="https://example.com/other"))
    listener.handle_update({"update_id": 1, "message": {
        "message_id": 1, "chat": {"id": int(GROUP), "type": "supergroup"},
        "from": {"id": 5, "is_bot": True}, "text": "https://example.com/bot"}})
    assert leads(store) == []


def test_commands(listener: TelegramListener, api: FakeTelegram) -> None:
    listener.handle_update(msg(text="/status@nbo_bot"))
    listener.handle_update(msg(text="/help"))
    listener.handle_update(msg(text="/start@some_other_bot"))
    texts = [m["text"] for m in api.sent("sendMessage")]
    assert len(texts) == 2 and "Waiting to be processed: 0" in texts[0]


def test_reactions_unavailable_falls_back_to_message(listener: TelegramListener,
                                                     api: FakeTelegram) -> None:
    api.reactions_work = False
    listener.handle_update(msg(text="https://example.com/z"))
    assert "Saved" in api.sent("sendMessage")[0]["text"]


def test_group_upgrade_saves_new_id(listener: TelegramListener, paths: Paths) -> None:
    listener.handle_update(msg(migrate_to_chat_id=-100999))
    assert listener.group_id == "-100999"
    assert '-100999' in paths.env_file.read_text(encoding="utf-8")


def test_poll_saves_offset_and_heartbeat(listener: TelegramListener, store: Store,
                                         api: FakeTelegram) -> None:
    batch = [msg(text="https://example.com/1"), msg(text="https://example.com/2")]
    api.updates.append(batch)
    assert listener.poll_once() == 2
    assert store.get_meta(OFFSET_KEY) == str(batch[-1]["update_id"] + 1)
    assert store.get_meta(HEARTBEAT_KEY)
    listener.poll_once()
    assert api.sent("getUpdates")[-1]["offset"] == batch[-1]["update_id"] + 1


def test_a_broken_message_doesnt_stop_the_batch(listener: TelegramListener, store: Store,
                                                api: FakeTelegram,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    good = msg(text="https://example.com/good")
    api.updates.append([{"update_id": 1, "message": "not a dict"}, good])
    listener.poll_once()
    assert [lead.urls for lead in leads(store)] == [["https://example.com/good"]]


def test_network_error_keeps_the_message_for_later(listener: TelegramListener, store: Store,
                                                   api: FakeTelegram) -> None:
    update = msg(chat=str(MEMBER), text="https://example.com/later")
    listener._members.clear()
    api.updates.append([update])
    api.fail_next["getChatMember"] = TelegramNetworkError("Couldn't reach Telegram.")
    with pytest.raises(TelegramNetworkError):
        listener.poll_once()
    assert store.get_meta(OFFSET_KEY) is None
    api.updates.append([update])
    listener.poll_once()
    assert len(leads(store)) == 1


def test_run_retries_then_stops(listener: TelegramListener, api: FakeTelegram) -> None:
    pauses: list[float] = []
    listener.sleep = pauses.append
    api.fail_next["getUpdates"] = TelegramNetworkError("offline")
    polls = iter([False, False, True])
    listener.run(should_stop=lambda: next(polls))
    assert pauses == [1.0]


def test_run_stops_on_conflict(listener: TelegramListener, api: FakeTelegram) -> None:
    api.fail_next["getUpdates"] = TelegramConflictError("Another program…")
    with pytest.raises(TelegramConflictError):
        listener.run(should_stop=lambda: False)


def test_read_message_ignores_unsupported_documents() -> None:
    incoming = read_message({"chat": {"id": 1}, "document": {
        "file_id": "d", "mime_type": "application/zip", "file_name": "x.zip"}})
    assert incoming.file_id is None


def test_lead_states_untouched(listener: TelegramListener, store: Store) -> None:
    listener.handle_update(msg(text="https://example.com/q"))
    assert store.lead_counts()[LeadState.PENDING] == 1


