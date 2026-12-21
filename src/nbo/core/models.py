"""The data model used by every stage: RawLead (what came in) and Event (what we extracted)."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
import uuid
from datetime import UTC, date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator, model_validator

NAIROBI = ZoneInfo("Africa/Nairobi")


def utcnow() -> datetime:
    return datetime.now(UTC)


class Category(StrEnum):
    MUSIC = "music"
    NIGHTLIFE = "nightlife"
    ARTS = "arts"
    COMEDY = "comedy"
    FILM = "film"
    TECH = "tech"
    BUSINESS = "business"
    SPORTS = "sports"
    FOOD = "food"
    FAMILY = "family"
    COMMUNITY = "community"
    FESTIVAL = "festival"
    OTHER = "other"


class Platform(StrEnum):
    TELEGRAM = "telegram"
    WEB = "web"
    RSS = "rss"
    API = "api"
    INSTAGRAM = "instagram"
    TIKTOK = "tiktok"
    X = "x"
    FACEBOOK = "facebook"
    YOUTUBE = "youtube"
    UPLOAD = "upload"


class EventStatus(StrEnum):
    NEW = "new"
    NEEDS_REVIEW = "needs_review"
    APPROVED = "approved"
    PUBLISHED = "published"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    PAST = "past"


class LeadState(StrEnum):
    """Where a lead is in the queue.

    pending → processing → done | needs_review | needs_media | failed.
    A failure goes back to pending until `max_attempts` is reached, then stays failed
    (the dead-letter state) until someone runs `nbo retry`.
    """

    PENDING = "pending"
    PROCESSING = "processing"
    DONE = "done"
    NEEDS_REVIEW = "needs_review"
    NEEDS_MEDIA = "needs_media"
    FAILED = "failed"


# ── Text helpers ──────────────────────────────────────────────────────────────

_FILLER_WORDS = {"the", "a", "an", "presents", "live", "at"}


def normalize_text(text: str | None) -> str:
    """Lowercase, remove accents, punctuation and filler words, collapse spaces.

    "The Alchemist — LIVE!" and "alchemist live" both become "alchemist".
    """
    if not text:
        return ""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).lower()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(word for word in text.split() if word not in _FILLER_WORDS)


def make_event_id(title: str, start: date | datetime, venue: str | None) -> str:
    """Stable ID from title + start date + venue, used to avoid duplicate Notion pages."""
    day = start.date() if isinstance(start, datetime) else start
    key = "|".join([normalize_text(title), day.isoformat(), normalize_text(venue)])
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


# ── Event ─────────────────────────────────────────────────────────────────────


class Price(BaseModel):
    is_free: bool = False
    starting_kes: int | None = Field(None, ge=0)
    raw_text: str | None = None

    @model_validator(mode="after")
    def _free_means_zero(self) -> Price:
        if self.is_free and self.starting_kes is None:
            self.starting_kes = 0
        return self


class MediaItem(BaseModel):
    type: Literal["image", "video"]
    original_url: str | None = None
    stored_path: str | None = None


class Event(BaseModel):
    """One event, in the shape every stage of the pipeline uses."""

    id: str = ""
    title: str = Field(min_length=1, max_length=200)
    about: str | None = None
    full_description: str | None = None
    start_datetime: datetime
    end_datetime: datetime | None = None
    is_recurring: bool = False
    recurrence_text: str | None = None
    venue_name: str | None = None
    venue_address: str | None = None
    area: str | None = None
    performers: list[str] = Field(default_factory=list)
    organizer: str | None = None
    category: Category = Category.OTHER
    tags: list[str] = Field(default_factory=list)
    price: Price = Field(default_factory=Price)
    ticket_urls: list[str] = Field(default_factory=list)
    age_restriction: str | None = None
    source_urls: list[str] = Field(default_factory=list)
    platform: Platform = Platform.TELEGRAM
    media: list[MediaItem] = Field(default_factory=list)
    raw_text: str = ""
    confidence: float = Field(0.0, ge=0, le=1)
    field_confidence: dict[str, float] = Field(default_factory=dict)
    status: EventStatus = EventStatus.NEW
    extraction_log: dict[str, object] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    @field_validator("title")
    @classmethod
    def _clean_title(cls, value: str) -> str:
        return " ".join(value.split())

    @field_validator("about")
    @classmethod
    def _short_about(cls, value: str | None) -> str | None:
        """Notion and graphics need a short blurb: trim to 300 characters on a word boundary."""
        if value and len(value) > 300:
            return value[:297].rsplit(" ", 1)[0] + "…"
        return value

    @field_validator("start_datetime", "end_datetime")
    @classmethod
    def _assume_nairobi(cls, value: datetime | None) -> datetime | None:
        """Times without a timezone are Nairobi time (EAT, UTC+3)."""
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=NAIROBI)
        return value

    @field_validator("performers", "tags", "ticket_urls", "source_urls")
    @classmethod
    def _dedupe_list(cls, values: list[str]) -> list[str]:
        seen: dict[str, str] = {}
        for value in values:
            cleaned = value.strip()
            if cleaned and cleaned.lower() not in seen:
                seen[cleaned.lower()] = cleaned
        return list(seen.values())

    @model_validator(mode="after")
    def _check_and_identify(self) -> Event:
        if self.end_datetime and self.end_datetime < self.start_datetime:
            raise ValueError("the event ends before it starts")
        if not self.id:
            self.id = make_event_id(self.title, self.start_datetime, self.venue_name)
        return self


# ── RawLead ───────────────────────────────────────────────────────────────────

_URL_RE = re.compile(r"https?://[^\s<>\"']+")


def find_urls(text: str | None) -> list[str]:
    """All links in a piece of text, with trailing punctuation removed, in order, no repeats."""
    if not text:
        return []
    urls = [url.rstrip(".,;:!?)]}'\"") for url in _URL_RE.findall(text)]
    return list(dict.fromkeys(urls))


def file_fingerprint(path: str | Path) -> str:
    """A short hash of a file's bytes: the same poster saved twice gets the same fingerprint."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()[:24]


class RawLead(BaseModel):
    """Something that might describe an event: a message, link, poster or video."""

    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    received_at: datetime = Field(default_factory=utcnow)
    source: str = "manual"
    platform: Platform = Platform.UPLOAD
    sender_id: str | None = None
    chat_id: str | None = None
    text: str = ""
    urls: list[str] = Field(default_factory=list)
    file_paths: list[str] = Field(default_factory=list)
    #: What identifies each file regardless of where it's saved (Telegram's file ID or a hash).
    file_fingerprints: list[str] = Field(default_factory=list)
    #: Images or videos found online (e.g. in an RSS item), downloaded later if needed.
    media_urls: list[str] = Field(default_factory=list)
    #: Groups messages that belong together (e.g. the photos of one Telegram album).
    external_key: str | None = None
    state: LeadState = LeadState.PENDING
    attempts: int = 0
    last_error: str | None = None
    event_id: str | None = None

    @property
    def content_hash(self) -> str:
        """Same links, files and text = same lead, so a repeat forward isn't processed twice.

        Links should already be normalised (see nbo.core.urls). Text only counts when there
        are no links or files, so the same link with a different comment is still a repeat.
        """
        files = sorted(self.file_fingerprints) or sorted(self.file_paths)
        payload = json.dumps(
            {
                "urls": sorted(self.urls),
                "files": files,
                "key": self.external_key or "",
                "text": normalize_text(self.text) if not (self.urls or files) else "",
            },
            sort_keys=True,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]

    @property
    def is_empty(self) -> bool:
        return not (self.text.strip() or self.urls or self.file_paths or self.media_urls)
