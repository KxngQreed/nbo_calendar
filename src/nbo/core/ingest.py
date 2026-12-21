"""Turning links, text and files into queued leads.

Used by `nbo add`, the Telegram listener and `nbo collect`, so every way in follows the same
rules: links are cleaned (see nbo.core.urls), repeats are spotted, and files are copied into
data/media so the originals can be moved or deleted safely.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from nbo.core.models import NAIROBI, Platform, RawLead, file_fingerprint, find_urls
from nbo.core.urls import detect_platform, normalize_url
from nbo.storage.db import Store

IMAGE_TYPES = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".heif", ".bmp"}
VIDEO_TYPES = {".mp4", ".mov", ".webm", ".mkv", ".m4v", ".3gp", ".avi"}
DOCUMENT_TYPES = {".pdf"}
MEDIA_TYPES = IMAGE_TYPES | VIDEO_TYPES | DOCUMENT_TYPES
TEXT_TYPES = {".txt", ".md", ".csv"}

# What may surround links in a "list of links" message: bullets, numbers, dashes, emoji…
_LIST_NOISE = re.compile(r"[\s\-–—•*·>|,;:.()\[\]0-9]|[^\w\s]", re.UNICODE)


# ── links and text ────────────────────────────────────────────────────────────


def clean_urls(urls: list[str]) -> list[str]:
    """Normalise links and drop repeats, keeping the order."""
    return list(dict.fromkeys(normalize_url(url) for url in urls if url.strip()))


def platform_for(urls: list[str], default: Platform) -> Platform:
    """Where the event was posted: the first link's platform (WEB for ordinary websites).

    `default` is used when there are no links (a poster or a typed description). How the
    lead reached us (Telegram, `nbo add`…) is kept separately in RawLead.source.
    """
    for url in urls:
        platform = detect_platform(url)
        if platform is not Platform.WEB:
            return platform
    return Platform.WEB if urls else default


def link_list(text: str) -> list[str] | None:
    """If a message is nothing but several links (a list), return them; else None.

    "1. https://a  2. https://b" → both links. "Fun gig tonight https://a https://b" → None,
    because the words are probably about one event and belong with the links.
    """
    urls = find_urls(text)
    if len(urls) < 2:
        return None
    rest = text
    for url in urls:
        rest = rest.replace(url, " ")
    words = _LIST_NOISE.sub(" ", rest).split()
    return urls if len(words) <= len(urls) else None  # allow e.g. "IG:", "TikTok" labels


def leads_from_text(
    text: str,
    *,
    source: str,
    platform: Platform,
    sender_id: str | None = None,
    chat_id: str | None = None,
) -> list[RawLead]:
    """One lead for a message, or one lead per link when the message is just a list of links."""
    listed = link_list(text)
    if listed:
        return [
            RawLead(source=source, platform=platform_for([u], platform), sender_id=sender_id,
                    chat_id=chat_id, urls=[normalize_url(u)])
            for u in listed
        ]
    urls = clean_urls(find_urls(text))
    if not (text.strip() or urls):
        return []
    return [RawLead(source=source, platform=platform_for(urls, platform), sender_id=sender_id,
                    chat_id=chat_id, text=text.strip(), urls=urls)]


# ── queueing ──────────────────────────────────────────────────────────────────


@dataclass
class QueueResult:
    added: list[RawLead] = field(default_factory=list)
    duplicates: list[RawLead] = field(default_factory=list)

    def merge(self, other: QueueResult) -> None:
        self.added += other.added
        self.duplicates += other.duplicates


def queue_leads(store: Store, leads: list[RawLead], dry_run: bool = False) -> QueueResult:
    """Add leads to the queue; leads already seen are counted as duplicates."""
    result = QueueResult()
    for lead in leads:
        if lead.is_empty:
            continue
        is_new = not store.has_lead(lead) if dry_run else store.add_lead(lead)
        (result.added if is_new else result.duplicates).append(lead)
    return result


# ── files (nbo add) ───────────────────────────────────────────────────────────


def media_folder(media_dir: Path, channel: str, now: datetime | None = None) -> Path:
    """data/media/<channel>/<YYYY-MM-DD>, e.g. data/media/telegram/2026-12-21."""
    day = (now or datetime.now(NAIROBI)).astimezone(NAIROBI)
    return media_dir / channel / day.strftime("%Y-%m-%d")


def store_file(source: Path, media_dir: Path) -> tuple[Path, str]:
    """Copy a file into data/media/manual. Returns (stored path, fingerprint).

    Files are named by fingerprint, so adding the same poster twice keeps one copy.
    """
    fingerprint = file_fingerprint(source)
    folder = media_folder(media_dir, "manual")
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{fingerprint}{source.suffix.lower()}"
    if not target.exists():
        shutil.copy2(source, target)
    return target, fingerprint


@dataclass
class AddPlan:
    """What `nbo add` found in the things it was given, before anything is queued."""

    leads: list[RawLead] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    #: Original file names, to show people "poster.jpg" rather than the stored copy's name.
    file_names: dict[str, str] = field(default_factory=dict)


def _read_text_file(path: Path) -> str:
    for encoding in ("utf-8-sig", "utf-16", "latin-1"):
        try:
            return path.read_text(encoding=encoding)
        except (UnicodeError, ValueError):
            continue
    return ""


def _text_file_leads(path: Path, note: str) -> list[RawLead]:
    """A text file is either a list of links (one per line) or one event description."""
    text = _read_text_file(path)
    lines = [line for line in text.splitlines() if line.strip()]
    with_links = [line for line in lines if find_urls(line)]
    if lines and len(with_links) / len(lines) >= 0.5:
        leads = []
        for line in with_links:
            line_urls = clean_urls(find_urls(line))
            extra = line
            for url in find_urls(line):
                extra = extra.replace(url, "")
            words = " ".join(part for part in (extra.strip(" -–•*\t"), note) if part)
            leads.append(RawLead(source="manual", platform=platform_for(line_urls, Platform.WEB),
                                 urls=line_urls, text=words))
        return leads
    combined = "\n\n".join(part for part in (text.strip(), note) if part)
    return leads_from_text(combined, source="manual", platform=Platform.UPLOAD)


def _expand(items: list[str], problems: list[str]) -> list[str | Path]:
    """Turn the arguments into links and files (folders are opened, one level deep)."""
    expanded: list[str | Path] = []
    for item in items:
        item = item.strip().strip('"').strip("'")
        if not item:
            continue
        if re.match(r"https?://", item, re.IGNORECASE):
            expanded.append(item)
            continue
        if re.match(r"(www\.|[\w-]+\.(com|co\.ke|ke|org|net|io|events?)\b/?)", item, re.I):
            expanded.append(f"https://{item}")
            continue
        path = Path(item).expanduser()
        if path.is_dir():
            files = sorted(p for p in path.iterdir()
                           if p.is_file() and p.suffix.lower() in MEDIA_TYPES | TEXT_TYPES)
            if not files:
                problems.append(f"No posters, videos or text files in the folder {path.name}.")
            expanded.extend(files)
        elif path.is_file():
            expanded.append(path)
        else:
            problems.append(f"Couldn't find “{item}”. Is it a full link (https://…) or a "
                            "file that exists?")
    return expanded


def plan_add(
    items: list[str], media_dir: Path, *, note: str = "", together: bool = False,
    max_file_mb: int = 200,
) -> AddPlan:
    """Work out the leads for `nbo add`. Each link or file is its own lead unless `together`."""
    plan = AddPlan()
    note = note.strip()
    urls: list[str] = []
    files: list[tuple[Path, str]] = []
    for item in _expand(items, plan.problems):
        if isinstance(item, str):
            urls.append(item)
            continue
        suffix = item.suffix.lower()
        if suffix in TEXT_TYPES:
            plan.leads += _text_file_leads(item, note)
        elif suffix not in MEDIA_TYPES:
            plan.problems.append(f"{item.name}: only images, videos, PDFs and .txt files "
                                 "can be added.")
        elif item.stat().st_size > max_file_mb * 1_000_000:
            plan.problems.append(f"{item.name} is larger than {max_file_mb} MB; skipped.")
        else:
            try:
                stored, fingerprint = store_file(item, media_dir)
                files.append((stored, fingerprint))
                plan.file_names[str(stored)] = item.name
            except OSError as exc:
                plan.problems.append(f"{item.name} couldn't be copied ({exc.strerror}).")

    urls = clean_urls(urls)
    if together and (urls or files):
        plan.leads.append(RawLead(
            source="manual", platform=platform_for(urls, Platform.UPLOAD), text=note, urls=urls,
            file_paths=[str(path) for path, _ in files],
            file_fingerprints=[fp for _, fp in files],
        ))
    else:
        for url in urls:
            plan.leads.append(RawLead(source="manual", platform=platform_for([url], Platform.WEB),
                                      urls=[url], text=note))
        for path, fingerprint in files:
            plan.leads.append(RawLead(source="manual", platform=Platform.UPLOAD, text=note,
                                      file_paths=[str(path)], file_fingerprints=[fingerprint]))
    if not items and note:  # just a description, no links or files
        plan.leads += leads_from_text(note, source="manual", platform=Platform.UPLOAD)
    return plan
