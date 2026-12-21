"""RSS / Atom feeds: each recent item becomes a lead (its link, title, summary and images)."""

from __future__ import annotations

import calendar
import html
import re
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar

import feedparser
import httpx
from loguru import logger

from nbo.core.health import CheckResult, Status
from nbo.core.ingest import clean_urls, platform_for
from nbo.core.models import Platform, RawLead, utcnow
from nbo.core.registry import Source, register
from nbo.utils.masking import mask

USER_AGENT = "LiveInNBO-EventBot/0.2"
_TAG = re.compile(r"<[^>]+>")


def strip_html(text: str) -> str:
    """Feed summaries are often HTML: keep the words, lose the tags."""
    text = re.sub(r"<(br|/p|/div|/li)\b[^>]*>", "\n", text or "", flags=re.IGNORECASE)
    text = html.unescape(_TAG.sub(" ", text))
    lines = (" ".join(line.split()) for line in text.splitlines())
    return "\n".join(line for line in lines if line)


def _published(entry: Any) -> datetime | None:
    for key in ("published_parsed", "updated_parsed"):
        value = entry.get(key)
        if value:
            return datetime.fromtimestamp(calendar.timegm(value), UTC)
    return None


def _media_urls(entry: Any) -> list[str]:
    urls: list[str] = []
    for item in entry.get("media_content", []) + entry.get("media_thumbnail", []):
        if item.get("url"):
            urls.append(item["url"])
    for link in entry.get("links", []):
        if link.get("rel") == "enclosure" and str(link.get("type", "")).startswith(
            ("image/", "video/")
        ):
            urls.append(link["href"])
    summary = entry.get("summary", "") or ""
    urls += re.findall(r"<img[^>]+src=[\"']([^\"']+)", summary, flags=re.IGNORECASE)
    return list(dict.fromkeys(url for url in urls if url.startswith("http")))


def entry_to_lead(entry: Any, feed_title: str) -> RawLead | None:
    link = entry.get("link") or ""
    title = strip_html(entry.get("title", ""))
    summary = ""
    if entry.get("content"):
        summary = strip_html(entry["content"][0].get("value", ""))
    summary = summary or strip_html(entry.get("summary", ""))
    text = "\n\n".join(part for part in (title, summary) if part)
    if feed_title:
        text = f"{text}\n\n(From the feed “{feed_title}”)" if text else ""
    urls = clean_urls([link]) if link.startswith("http") else []
    if not (urls or summary):
        return None
    return RawLead(
        source="rss",
        platform=platform_for(urls, Platform.RSS) if urls else Platform.RSS,
        text=text[:8000],
        urls=urls,
        media_urls=_media_urls(entry),
        external_key=None if urls else f"rss:{entry.get('id') or title}",
    )


@register
class RssSource(Source):
    name: ClassVar[str] = "rss"
    description: ClassVar[str] = "Reads the RSS feeds listed under rss_feeds in config.yaml."

    def fetch(self, url: str) -> bytes:
        timeout = self.ctx.settings.config.pipeline.request_timeout_seconds
        response = httpx.get(url, timeout=timeout, follow_redirects=True,
                             headers={"User-Agent": USER_AGENT})
        response.raise_for_status()
        return response.content

    def collect(self) -> Iterable[RawLead]:
        config = self.ctx.settings.config
        cutoff = utcnow() - timedelta(days=config.rss_max_age_days)
        for feed_url in config.rss_feeds:
            try:
                parsed = feedparser.parse(self.fetch(feed_url))
            except httpx.HTTPStatusError as exc:
                self.problems.append(
                    f"The feed {feed_url} answered with error {exc.response.status_code}.")
                continue
            except httpx.HTTPError as exc:
                logger.warning("RSS {} failed: {}", feed_url, mask(exc))
                self.problems.append(f"Couldn't reach the feed {feed_url}.")
                continue
            if not parsed.entries and not parsed.get("version"):
                self.problems.append(f"{feed_url} doesn't look like an RSS feed.")
                continue
            feed_title = strip_html(parsed.feed.get("title", ""))
            for entry in parsed.entries:
                published = _published(entry)
                if published and published < cutoff:
                    continue
                lead = entry_to_lead(entry, feed_title)
                if lead:
                    yield lead

    def health_checks(self) -> list[CheckResult]:
        feeds = self.ctx.settings.config.rss_feeds
        if not feeds:
            return [CheckResult("RSS feeds", Status.SKIP, "No feeds listed in config.yaml")]
        return [CheckResult("RSS feeds", Status.OK, f"{len(feeds)} feed(s) listed")]
