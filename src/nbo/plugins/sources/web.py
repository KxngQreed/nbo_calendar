"""Websites: watch event pages listed under `websites` in config.yaml.

A plain link: the page becomes a lead whenever its text changes (so a "What's on" page is
re-read after it's updated, not every time). With `follow_links: true`, each event link on
the page becomes its own lead instead. robots.txt is respected.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from typing import ClassVar
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup
from loguru import logger

from nbo.core.health import CheckResult, Status
from nbo.core.ingest import clean_urls, platform_for
from nbo.core.models import Platform, RawLead
from nbo.core.registry import PluginContext, Source, register
from nbo.core.settings import WebsiteConfig
from nbo.core.urls import normalize_url
from nbo.plugins.sources.rss import USER_AGENT
from nbo.utils.masking import mask

MAX_PAGE_TEXT = 8000
_SKIP_SCHEMES = ("mailto:", "tel:", "javascript:", "#", "whatsapp:")
# Site pages that are never events (matched against whole parts of the address).
_SKIP_PAGES = {"login", "signin", "sign-in", "register", "signup", "cart", "checkout", "privacy",
               "privacy-policy", "terms", "contact", "contact-us", "about", "about-us", "faq",
               "account", "search", "feed", "wp-login.php", "tag", "category", "author"}


def page_text(soup: BeautifulSoup) -> str:
    """The readable words on a page, without menus, scripts and styling."""
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "header", "form"]):
        tag.decompose()
    lines = (" ".join(line.split()) for line in soup.get_text("\n").splitlines())
    return "\n".join(line for line in lines if line)


def page_image(soup: BeautifulSoup, base_url: str) -> list[str]:
    tag = soup.find("meta", property="og:image") or soup.find("meta", attrs={"name": "og:image"})
    content = tag.get("content") if tag else None
    return [urljoin(base_url, str(content))] if content else []


def event_links(soup: BeautifulSoup, site: WebsiteConfig) -> list[str]:
    """Links on the page that probably lead to single events, in page order."""
    base_host = urlsplit(site.url).netloc.lower().removeprefix("www.")
    own = normalize_url(site.url)
    found: list[str] = []
    for anchor in soup.find_all("a", href=True):
        href = str(anchor["href"]).strip()
        if not href or href.lower().startswith(_SKIP_SCHEMES):
            continue
        url = urljoin(site.url, href)
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"}:
            continue
        if site.link_contains:
            if site.link_contains.lower() not in url.lower():
                continue
        else:
            host = parts.netloc.lower().removeprefix("www.")
            segments = {seg.lower() for seg in parts.path.split("/") if seg}
            if host != base_host or segments & _SKIP_PAGES or not segments:
                continue
        clean = normalize_url(url)
        if clean != own and clean not in found:
            found.append(clean)
    return found[: site.max_links]


@register
class WebSource(Source):
    name: ClassVar[str] = "web"
    description: ClassVar[str] = "Checks the websites listed under websites in config.yaml."

    def __init__(self, ctx: PluginContext) -> None:
        super().__init__(ctx)
        self._robots: dict[str, RobotFileParser | None] = {}

    # ── fetching ──────────────────────────────────────────────────────────────

    def _get(self, url: str) -> httpx.Response:
        timeout = self.ctx.settings.config.pipeline.request_timeout_seconds
        return httpx.get(url, timeout=timeout, follow_redirects=True,
                         headers={"User-Agent": USER_AGENT})

    def allowed(self, url: str) -> bool:
        """Does the site's robots.txt allow us to read this page? (Unreadable = allowed.)"""
        parts = urlsplit(url)
        root = f"{parts.scheme}://{parts.netloc}"
        if root not in self._robots:
            parser: RobotFileParser | None = None
            try:
                response = self._get(f"{root}/robots.txt")
                if response.status_code == 200:
                    parser = RobotFileParser()
                    parser.parse(response.text.splitlines())
            except httpx.HTTPError:
                parser = None
            self._robots[root] = parser
        parser = self._robots[root]
        return parser is None or parser.can_fetch(USER_AGENT, url)

    def fetch_page(self, url: str) -> BeautifulSoup | None:
        if not self.allowed(url):
            self.problems.append(f"{url} asks robots not to read it, so it was skipped.")
            return None
        try:
            response = self._get(url)
        except httpx.HTTPError as exc:
            logger.warning("Web {} failed: {}", url, mask(exc))
            self.problems.append(f"Couldn't reach {url}.")
            return None
        if response.status_code >= 400:
            self.problems.append(f"{url} answered with error {response.status_code}.")
            return None
        if "html" not in response.headers.get("content-type", "text/html"):
            self.problems.append(f"{url} isn't a web page.")
            return None
        return BeautifulSoup(response.text, "html.parser")

    # ── collecting ────────────────────────────────────────────────────────────

    def collect(self) -> Iterable[RawLead]:
        for site in self.ctx.settings.config.websites:
            soup = self.fetch_page(site.url)
            if soup is None:
                continue
            if site.follow_links:
                links = event_links(soup, site)
                if not links:
                    self.problems.append(f"No event links found on {site.url}.")
                for link in links:
                    yield RawLead(source="web", platform=platform_for([link], Platform.WEB),
                                  urls=[link], text=f"(Found on {site.url})")
                continue
            lead = self._changed_page_lead(site, soup)
            if lead:
                yield lead

    def _changed_page_lead(self, site: WebsiteConfig, soup: BeautifulSoup) -> RawLead | None:
        image = page_image(soup, site.url)
        text = page_text(soup)
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        store = self.ctx.store
        meta_key = f"web_page_hash:{normalize_url(site.url)}"
        if store.get_meta(meta_key) == digest:
            return None  # unchanged since last time
        if not self.ctx.dry_run:
            store.set_meta(meta_key, digest)
        return RawLead(
            source="web", platform=Platform.WEB, urls=clean_urls([site.url]),
            text=text[:MAX_PAGE_TEXT], media_urls=image, external_key=f"web:{digest}",
        )

    def health_checks(self) -> list[CheckResult]:
        sites = self.ctx.settings.config.websites
        if not sites:
            return [CheckResult("Websites", Status.SKIP, "No websites listed in config.yaml")]
        return [CheckResult("Websites", Status.OK, f"{len(sites)} website(s) listed")]
