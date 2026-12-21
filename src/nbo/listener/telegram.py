"""The Telegram listener: saves everything the team sends the bot to the lead queue.

Telegram keeps undelivered bot messages for only about 24 hours, so this runs all the time
(`nbo listener start`) and queues messages straight away. The pipeline processes them later.

Who can use the bot
    • Messages in the team group (TELEGRAM_GROUP_ID) are accepted.
    • Private messages are accepted from members of that group.
    • Everything else is ignored, with one polite reply per hour to non-members.

What counts as a lead in the group (so normal chat is left alone)
    a link, a photo/video/PDF, a forwarded post, a message mentioning the bot, or /add.
    In a private chat, anything that isn't a command is a lead.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger

from nbo.core.envfile import save_env
from nbo.core.errors import ServiceError
from nbo.core.ingest import clean_urls, leads_from_text, media_folder, platform_for
from nbo.core.models import LeadState, Platform, RawLead, find_urls, utcnow
from nbo.core.settings import Settings
from nbo.storage.db import Store
from nbo.utils.masking import mask
from nbo.utils.services import (
    FileTooLargeError,
    TelegramAPI,
    TelegramAuthError,
    TelegramConflictError,
    TelegramNetworkError,
)

LONG_POLL_SECONDS = 25
MEMBER_CACHE_SECONDS = 600
REFUSAL_INTERVAL_SECONDS = 3600
MAX_BACKOFF_SECONDS = 300
TELEGRAM_FILE_LIMIT = 20 * 1024 * 1024  # bots can't download bigger files
MAX_UPDATE_ATTEMPTS = 3

OFFSET_KEY = "telegram_offset"
HEARTBEAT_KEY = "listener_heartbeat"
STOP_KEY = "listener_stop"

MEMBER_STATUSES = {"creator", "administrator", "member"}
DOCUMENT_TYPES = ("image/", "video/", "application/pdf")

SAVED, DUPLICATE = "👍", "👌"

HELP_TEXT = (
    "Hi! I collect Nairobi events for the Live In NBO calendar.\n\n"
    "Send me (or the team group) any of these:\n"
    "• a link to an event post (Instagram, TikTok, X, a website…)\n"
    "• an event poster or video\n"
    "• a forwarded post, or a description of the event\n\n"
    "In the group I react 👍 when I've saved something and 👌 if I already had it.\n\n"
    "Commands: /add (reply to a message to save it), /status, /help"
)
REFUSAL_TEXT = (
    "Sorry, this bot only takes events from the Live In NBO team. "
    "Ask a team member to add you to the team group, then try again."
)
TOO_BIG_TEXT = (
    "That file is over 20 MB, so I can't download it. Please send the link to the post "
    "instead, or a screenshot of the poster."
)


@dataclass
class Incoming:
    """The useful parts of one Telegram message."""

    text: str = ""
    urls: list[str] = field(default_factory=list)
    file_id: str | None = None
    file_unique_id: str | None = None
    file_size: int = 0
    file_suffix: str = ""
    forwarded_from: str | None = None
    album_id: str | None = None

    @property
    def has_content(self) -> bool:
        return bool(self.text.strip() or self.urls or self.file_id)


def _entity_urls(message: dict[str, Any]) -> list[str]:
    """Links hidden behind words ("tickets here") are only in the message's entities."""
    urls = []
    for key in ("entities", "caption_entities"):
        for entity in message.get(key) or []:
            if entity.get("type") == "text_link" and entity.get("url"):
                urls.append(entity["url"])
    return urls


def _forward_source(message: dict[str, Any]) -> str | None:
    origin = message.get("forward_origin") or {}
    chat = origin.get("chat") or origin.get("sender_chat") or message.get("forward_from_chat")
    user = origin.get("sender_user") or message.get("forward_from")
    if chat:
        name = chat.get("title") or chat.get("username")
        return f"{name} (@{chat['username']})" if chat.get("username") else name
    if user:
        return " ".join(filter(None, [user.get("first_name"), user.get("last_name")])) or None
    return origin.get("sender_user_name") or message.get("forward_sender_name")


def _pick_file(message: dict[str, Any]) -> tuple[dict[str, Any], str] | None:
    if message.get("photo"):
        return message["photo"][-1], ".jpg"  # the last size is the largest
    for key, suffix in (("video", ".mp4"), ("animation", ".mp4"), ("video_note", ".mp4")):
        if message.get(key):
            return message[key], suffix
    document = message.get("document")
    if document and str(document.get("mime_type", "")).startswith(DOCUMENT_TYPES):
        name = str(document.get("file_name") or "")
        suffix = Path(name).suffix.lower() or (
            ".pdf" if document["mime_type"] == "application/pdf" else "")
        return document, suffix
    return None


def read_message(message: dict[str, Any], bot_username: str = "") -> Incoming:
    text = message.get("text") or message.get("caption") or ""
    if bot_username:
        text = text.replace(f"@{bot_username}", "").strip()
    if text.startswith("/add"):
        text = text.split(maxsplit=1)[1] if " " in text else ""
    incoming = Incoming(text=text, urls=list(dict.fromkeys(find_urls(text)
                                                           + _entity_urls(message))))
    picked = _pick_file(message)
    if picked:
        info, suffix = picked
        incoming.file_id = info.get("file_id")
        incoming.file_unique_id = info.get("file_unique_id")
        incoming.file_size = int(info.get("file_size") or 0)
        incoming.file_suffix = suffix
    incoming.forwarded_from = _forward_source(message)
    if message.get("media_group_id"):
        incoming.album_id = f"tg-album:{message['chat']['id']}:{message['media_group_id']}"
    return incoming


class TelegramListener:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        api: TelegramAPI | None = None,
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        settings.secrets.require("telegram_bot_token", "telegram_group_id")
        self.settings = settings
        self.store = store
        self.api = api or TelegramAPI(
            settings.secrets.get("telegram_bot_token") or "",
            settings.config.pipeline.request_timeout_seconds,
        )
        self.group_id = str(settings.secrets.get("telegram_group_id"))
        self.sleep = sleep
        self.clock = clock
        self.bot_id: int | None = None
        self.bot_username = ""
        self._members: dict[int, tuple[bool, float]] = {}
        self._refused: dict[int, float] = {}
        self._update_attempts: dict[int, int] = {}
        self.max_bytes = min(TELEGRAM_FILE_LIMIT,
                             settings.config.pipeline.max_download_mb * 1024 * 1024)

    # ── running ───────────────────────────────────────────────────────────────

    def start(self) -> None:
        """Check the token and switch off any webhook (it would stop getUpdates working)."""
        me = self.api.call("getMe")
        self.bot_id = me["id"]
        self.bot_username = me.get("username", "")
        self.api.call("deleteWebhook", drop_pending_updates=False)
        logger.info("Listening as @{} for the group {}", self.bot_username, self.group_id)

    def run(self, should_stop: Callable[[], bool] | None = None) -> None:
        """Poll Telegram until stopped. Network trouble is retried with growing pauses."""
        should_stop = should_stop or self.stop_requested
        started = False
        delay = 1.0
        while not should_stop():
            try:
                if not started:  # retried too: the computer may start before the internet
                    self.start()
                    started = True
                self.poll_once()
                delay = 1.0
            except (TelegramAuthError, TelegramConflictError):
                raise  # retrying can't fix these
            except Exception as exc:
                if isinstance(exc, ServiceError):
                    logger.warning("Telegram problem: {} (retrying in {:.0f}s)",
                                   exc.message, delay)
                else:
                    logger.exception("Listener error (retrying in {:.0f}s)", delay)
                self.sleep(delay)
                delay = min(delay * 2, MAX_BACKOFF_SECONDS)

    def stop_requested(self) -> bool:
        return self.store.get_meta(STOP_KEY) == "1"

    def poll_once(self) -> int:
        """Fetch and handle one batch of messages. Returns how many updates were handled."""
        self.store.set_meta(HEARTBEAT_KEY, utcnow().isoformat())
        offset = int(self.store.get_meta(OFFSET_KEY) or 0)
        params: dict[str, Any] = {"timeout": LONG_POLL_SECONDS, "allowed_updates": ["message"]}
        if offset:
            params["offset"] = offset
        updates = self.api.call("getUpdates", http_timeout=LONG_POLL_SECONDS + 15, **params)
        for update in updates:
            update_id = int(update["update_id"])
            try:
                self.handle_update(update)
            except TelegramNetworkError:
                # Keep the offset: this message is fetched again once Telegram is reachable.
                attempts = self._update_attempts.get(update_id, 0) + 1
                self._update_attempts[update_id] = attempts
                if attempts < MAX_UPDATE_ATTEMPTS:
                    raise
                logger.error("Gave up on Telegram update {} after {} tries", update_id, attempts)
            except Exception:
                logger.exception("Couldn't handle Telegram update {}", update_id)
            self.store.set_meta(OFFSET_KEY, str(update_id + 1))
            self._update_attempts.pop(update_id, None)
        return len(updates)

    # ── one message ───────────────────────────────────────────────────────────

    def handle_update(self, update: dict[str, Any]) -> None:
        message = update.get("message")
        if not message:
            return
        chat = message.get("chat") or {}
        chat_id = str(chat.get("id"))
        sender = message.get("from") or {}

        if message.get("migrate_to_chat_id") and chat_id == self.group_id:
            self._group_moved(str(message["migrate_to_chat_id"]))
            return
        if sender.get("is_bot"):
            return

        chat_type = chat.get("type")
        if chat_type == "private":
            if not self.settings.config.telegram.allow_private_messages:
                return
            if not self.is_member(int(sender.get("id", 0))):
                self._refuse(message)
                return
            self._handle_private(message)
        elif chat_type in {"group", "supergroup"} and chat_id == self.group_id:
            self._handle_group(message)

    def _handle_private(self, message: dict[str, Any]) -> None:
        command = self._command(message)
        if command in {"start", "help"}:
            self.reply(message, HELP_TEXT)
        elif command == "status":
            self.reply(message, self.status_text())
        elif command == "upcoming":
            self.reply(message, "The list of upcoming events is coming in a later update.")
        elif command and command != "add":
            self.reply(message, "I don't know that command. " + HELP_TEXT.split("\n\n")[-1])
        else:
            incoming = read_message(message, self.bot_username)
            if not (incoming.urls or incoming.file_id or len(incoming.text.strip()) >= 15):
                self.reply(message, HELP_TEXT)
                return
            self._save(message, incoming, private=True)

    def _handle_group(self, message: dict[str, Any]) -> None:
        command = self._command(message)
        if command in {"start", "help"}:
            self.reply(message, HELP_TEXT)
            return
        if command == "status":
            self.reply(message, self.status_text())
            return
        if command == "upcoming":
            self.reply(message, "The list of upcoming events is coming in a later update.")
            return
        if command and command != "add":
            return  # probably meant for another bot
        source = message
        if command == "add" and message.get("reply_to_message"):
            source = message["reply_to_message"]  # "/add" as a reply saves that message
        incoming = read_message(source, self.bot_username)
        mentioned = bool(self.bot_username) and f"@{self.bot_username}" in (
            message.get("text") or message.get("caption") or "")
        if not (incoming.urls or incoming.file_id or incoming.forwarded_from
                or mentioned or command == "add"):
            return  # ordinary conversation
        if not incoming.has_content:
            self.reply(message, "Send /add with a link, or reply /add to a message to save it.")
            return
        self._save(message, incoming, private=False)

    def _command(self, message: dict[str, Any]) -> str | None:
        text = (message.get("text") or "").strip()
        if not text.startswith("/"):
            return None
        word = text.split()[0][1:]
        name, _, target = word.partition("@")
        if target and self.bot_username and target.lower() != self.bot_username.lower():
            return "other-bot"
        return name.lower()

    # ── saving ────────────────────────────────────────────────────────────────

    def _save(self, message: dict[str, Any], incoming: Incoming, *, private: bool) -> None:
        sender_id = str((message.get("from") or {}).get("id", ""))
        chat_id = str(message["chat"]["id"])
        text = incoming.text.strip()
        if incoming.forwarded_from:
            text = f"{text}\n\n(Forwarded from {incoming.forwarded_from})".strip()

        if incoming.album_id and self._add_to_album(message, incoming, text):
            return

        if incoming.file_id:
            leads = [RawLead(
                source="telegram",
                platform=platform_for(clean_urls(incoming.urls), Platform.TELEGRAM),
                sender_id=sender_id, chat_id=chat_id, text=text,
                urls=clean_urls(incoming.urls),
                file_fingerprints=[incoming.file_unique_id or incoming.file_id],
                external_key=incoming.album_id,
            )]
        else:
            combined = text
            hidden = [url for url in incoming.urls if url not in text]
            if hidden:
                combined = f"{text}\n" + "\n".join(hidden)
            leads = leads_from_text(combined.strip(), source="telegram",
                                    platform=Platform.TELEGRAM, sender_id=sender_id,
                                    chat_id=chat_id)

        new = [lead for lead in leads if not self.store.has_lead(lead)]
        if not new:
            self.acknowledge(message, duplicate=True, private=private)
            return
        too_big = False
        for lead in new:
            if incoming.file_id:
                too_big = not self._download(incoming, lead)
                if too_big and not (lead.text or lead.urls):
                    continue  # nothing else to go on: ask for a link instead
            self.store.add_lead(lead)
            logger.info("Saved lead {} from Telegram ({})", lead.id, lead.platform.value)
        if too_big:
            self.reply(message, TOO_BIG_TEXT)
        else:
            self.acknowledge(message, duplicate=False, private=private)

    def _add_to_album(self, message: dict[str, Any], incoming: Incoming, text: str) -> bool:
        """Albums arrive as one message per photo; they're saved as one lead."""
        assert incoming.album_id
        lead = RawLead(file_fingerprints=[incoming.file_unique_id or ""])
        if not self._download(incoming, lead):
            return True  # a too-big album item is skipped silently
        return self.store.extend_lead(
            incoming.album_id, text=text, urls=clean_urls(incoming.urls),
            file_paths=lead.file_paths, file_fingerprints=lead.file_fingerprints,
        )

    def _download(self, incoming: Incoming, lead: RawLead) -> bool:
        """Download the message's file into data/media/telegram. False if it's too big."""
        assert incoming.file_id
        if incoming.file_size > self.max_bytes:
            return False
        name = f"{incoming.file_unique_id or lead.id}{incoming.file_suffix}"
        target = media_folder(self.settings.paths.media_dir, "telegram") / name
        try:
            if not target.exists():
                self.api.download_file(incoming.file_id, target, self.max_bytes)
        except FileTooLargeError:
            return False
        lead.file_paths = [str(target)]
        return True

    # ── replies ───────────────────────────────────────────────────────────────

    def acknowledge(self, message: dict[str, Any], *, duplicate: bool, private: bool) -> None:
        mode = "messages" if private else self.settings.config.telegram.reply_in_group
        if mode == "silent":
            return
        if mode == "reactions":
            try:
                self.api.call("setMessageReaction", chat_id=message["chat"]["id"],
                              message_id=message["message_id"],
                              reaction=[{"type": "emoji",
                                         "emoji": DUPLICATE if duplicate else SAVED}])
                return
            except TelegramNetworkError:
                raise
            except ServiceError:
                pass  # reactions switched off in this group: fall back to a message
        self.reply(message, "Already saved 👌" if duplicate
                   else "Saved ✅ It'll be added in the next run.")

    def reply(self, message: dict[str, Any], text: str) -> None:
        try:
            self.api.call("sendMessage", chat_id=message["chat"]["id"], text=text,
                          reply_parameters={"message_id": message["message_id"],
                                            "allow_sending_without_reply": True})
        except TelegramNetworkError:
            raise
        except ServiceError as exc:
            logger.warning("Couldn't reply on Telegram: {}", mask(exc.message))

    def status_text(self) -> str:
        counts = self.store.lead_counts()
        return (
            "Live In NBO queue\n"
            f"• Waiting to be processed: {counts[LeadState.PENDING]}\n"
            f"• Needs a human check: {counts[LeadState.NEEDS_REVIEW]}\n"
            f"• Failed: {counts[LeadState.FAILED]}\n"
            f"• Done: {counts[LeadState.DONE]}"
        )

    # ── access ────────────────────────────────────────────────────────────────

    def is_member(self, user_id: int) -> bool:
        """Is this person in the team group? Answers are remembered for 10 minutes."""
        now = self.clock()
        cached = self._members.get(user_id)
        if cached and now - cached[1] < MEMBER_CACHE_SECONDS:
            return cached[0]
        try:
            member = self.api.call("getChatMember", chat_id=self.group_id, user_id=user_id)
            status = member.get("status")
            allowed = status in MEMBER_STATUSES or (
                status == "restricted" and bool(member.get("is_member")))
        except TelegramNetworkError:
            raise
        except ServiceError:
            allowed = False  # e.g. "user not found": they've never been in the group
        self._members[user_id] = (allowed, now)
        return allowed

    def _refuse(self, message: dict[str, Any]) -> None:
        user_id = int((message.get("from") or {}).get("id", 0))
        now = self.clock()
        last = self._refused.get(user_id)
        if last is not None and now - last < REFUSAL_INTERVAL_SECONDS:
            return
        self._refused[user_id] = now
        logger.info("Refused a private message from a non-member")
        self.reply(message, REFUSAL_TEXT)

    def _group_moved(self, new_id: str) -> None:
        """Telegram gives a group a new ID when it becomes a 'supergroup'. Follow it."""
        logger.warning("The team group moved to a new ID; saving it")
        save_env(self.settings.paths, "TELEGRAM_GROUP_ID", new_id)
        self.group_id = new_id


def heartbeat_age(store: Store, now: datetime | None = None) -> float | None:
    """Seconds since the listener last checked Telegram (None if it never has)."""
    value = store.get_meta(HEARTBEAT_KEY)
    if not value:
        return None
    return ((now or utcnow()) - datetime.fromisoformat(value)).total_seconds()
