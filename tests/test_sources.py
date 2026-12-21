from __future__ import annotations

from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest
import yaml

from nbo.core.collect import run_collect
from nbo.core.models import Platform
from nbo.core.paths import Paths
from nbo.core.registry import PluginContext
from nbo.core.settings import Settings
from nbo.plugins.sources.rss import RssSource, strip_html
from nbo.plugins.sources.web import WebSource
from nbo.storage.db import Store


def _feed(*items: tuple[str, str, datetime]) -> bytes:
    body = "".join(
        f"<item><title>{title}</title><link>{link}</link>"
        f"<description>&lt;p&gt;Live at &lt;b&gt;KNT&lt;/b&gt;&lt;/p&gt;"
        f"&lt;img src=\"https://img.example/{title}.jpg\"&gt;</description>"
        f"<pubDate>{format_datetime(when)}</pubDate></item>"
        for title, link, when in items
    )
    return (f'<?xml version="1.0"?><rss version="2.0"><channel><title>Nairobi Gigs</title>'
            f"{body}</channel></rss>").encode()


def _configure(paths: Paths, **values: object) -> Settings:
    raw = yaml.safe_load(paths.config_file.read_text(encoding="utf-8"))
    raw.update(values)
    paths.config_file.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return Settings.load(paths)


def test_strip_html() -> None:
    assert strip_html("<p>Hello <b>Nairobi</b></p><p>Sat&nbsp;8pm</p>") == "Hello Nairobi\nSat 8pm"


def test_rss_reads_recent_items(paths: Paths, store: Store,
                                monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime.now(UTC)
    feed = _feed(("Jazz", "https://example.com/jazz?utm_source=rss", now),
                 ("Old", "https://example.com/old", now - timedelta(days=60)))
    settings = _configure(paths, rss_feeds=["https://example.com/feed"])
    source = RssSource(PluginContext(settings, store))
    monkeypatch.setattr(source, "fetch", lambda url: feed)
    [lead] = list(source.collect())
    assert lead.urls == ["https://example.com/jazz"] and lead.source == "rss"
    assert "Jazz" in lead.text and "Live at KNT" in lead.text and "Nairobi Gigs" in lead.text
    assert lead.media_urls == ["https://img.example/Jazz.jpg"]
    assert lead.platform is Platform.WEB


def test_rss_problems_dont_stop_other_feeds(paths: Paths, store: Store,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _configure(paths, rss_feeds=["https://down.example/feed",
                                            "https://notfeed.example/",
                                            "https://ok.example/feed"])
    source = RssSource(PluginContext(settings, store))

    def fetch(url: str) -> bytes:
        if "down" in url:
            raise httpx.ConnectError("boom")
        if "notfeed" in url:
            return b"<html><body>hello</body></html>"
        return _feed(("Ok", "https://ok.example/e", datetime.now(UTC)))

    monkeypatch.setattr(source, "fetch", fetch)
    assert len(list(source.collect())) == 1
    assert len(source.problems) == 2


PAGE = """<html><head><meta property="og:image" content="/poster.jpg"></head><body>
<nav><a href="/about">About</a></nav>
<h1>What's on</h1><p>Friday: Afro-house night</p>
<a href="/events/afro-house">Afro-house</a>
<a href="https://shop.example/events/x">Elsewhere</a>
<a href="/events/comedy?utm_source=site">Comedy</a>
<a href="mailto:hi@example.com">Mail</a>
<a href="/login">Log in</a>
</body></html>"""


class FakeResponse:
    def __init__(self, text: str, status: int = 200, kind: str = "text/html") -> None:
        self.text, self.status_code = text, status
        self.headers = {"content-type": kind}


def _web(settings: Settings, store: Store, monkeypatch: pytest.MonkeyPatch,
         pages: dict[str, FakeResponse], dry_run: bool = False) -> WebSource:
    source = WebSource(PluginContext(settings, store, dry_run=dry_run))
    monkeypatch.setattr(source, "_get", lambda url: pages.get(url, FakeResponse("", 404)))
    return source


def test_web_page_is_a_lead_only_when_it_changes(paths: Paths, store: Store,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _configure(paths, websites=["https://club.example/whats-on"])
    pages = {"https://club.example/whats-on": FakeResponse(PAGE)}
    [lead] = list(_web(settings, store, monkeypatch, pages).collect())
    assert lead.urls == ["https://club.example/whats-on"]
    assert "Afro-house night" in lead.text and "About" not in lead.text  # menus removed
    assert lead.media_urls == ["https://club.example/poster.jpg"]
    assert list(_web(settings, store, monkeypatch, pages).collect()) == []
    pages["https://club.example/whats-on"] = FakeResponse(PAGE.replace("Friday", "Saturday"))
    assert len(list(_web(settings, store, monkeypatch, pages).collect())) == 1


def test_web_follow_links(paths: Paths, store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _configure(paths, websites=[{"url": "https://club.example/whats-on",
                                            "follow_links": True}])
    pages = {"https://club.example/whats-on": FakeResponse(PAGE)}
    found = [lead.urls[0] for lead in _web(settings, store, monkeypatch, pages).collect()]
    assert found == ["https://club.example/events/afro-house",
                     "https://club.example/events/comedy"]


def test_web_link_contains_allows_other_sites(paths: Paths, store: Store,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _configure(paths, websites=[{"url": "https://club.example/whats-on",
                                            "follow_links": True, "link_contains": "/events/",
                                            "max_links": 2}])
    pages = {"https://club.example/whats-on": FakeResponse(PAGE)}
    found = [lead.urls[0] for lead in _web(settings, store, monkeypatch, pages).collect()]
    assert found == ["https://club.example/events/afro-house", "https://shop.example/events/x"]


def test_web_respects_robots_txt(paths: Paths, store: Store,
                                 monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _configure(paths, websites=["https://club.example/whats-on"])
    pages = {"https://club.example/robots.txt": FakeResponse("User-agent: *\nDisallow: /"),
             "https://club.example/whats-on": FakeResponse(PAGE)}
    source = _web(settings, store, monkeypatch, pages)
    assert list(source.collect()) == [] and "robots" in source.problems[0]


def test_web_errors_become_problems(paths: Paths, store: Store,
                                    monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _configure(paths, websites=["https://club.example/gone",
                                           "https://club.example/file.pdf"])
    pages = {"https://club.example/file.pdf": FakeResponse("%PDF", kind="application/pdf")}
    source = _web(settings, store, monkeypatch, pages)
    assert list(source.collect()) == []
    assert len(source.problems) == 2


def test_collect_records_a_run_and_survives_a_crash(paths: Paths, store: Store,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _configure(paths, rss_feeds=["https://example.com/feed"],
                          websites=["https://club.example/whats-on"])
    monkeypatch.setattr(RssSource, "fetch", lambda self, url: _feed(
        ("A", "https://example.com/a", datetime.now(UTC))))

    def broken(self: WebSource) -> None:
        raise RuntimeError("bug")

    monkeypatch.setattr(WebSource, "collect", broken)
    report = run_collect(settings)
    assert report.added == 1
    assert [s.crashed for s in report.sources] == [False, True]
    run = store.last_run("collect")
    assert run is not None and run.status == "partial" and run.stats["added"] == 1
    again = run_collect(settings, dry_run=True)
    assert again.added == 0 and again.duplicates == 1


def test_website_config_accepts_text_or_options(paths: Paths) -> None:
    settings = _configure(paths, websites=["https://a.example", {"url": "https://b.example",
                                                                 "follow_links": True}])
    sites = settings.config.websites
    assert [s.follow_links for s in sites] == [False, True]


