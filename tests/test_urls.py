from __future__ import annotations

import pytest

from nbo.core.models import Platform
from nbo.core.urls import detect_platform, normalize_url


@pytest.mark.parametrize(("raw", "clean"), [
    ("https://www.instagram.com/reel/C1abc/?igsh=xyz123", "https://instagram.com/p/C1abc"),
    ("https://instagram.com/p/C1abc/", "https://instagram.com/p/C1abc"),
    ("https://www.instagram.com/someclub/p/C1abc/?img_index=2", "https://instagram.com/p/C1abc"),
    ("http://twitter.com/club/status/123?s=20&t=abc", "https://x.com/club/status/123"),
    ("https://youtu.be/dQw4w9?si=abc", "https://youtube.com/watch?v=dQw4w9"),
    ("https://youtube.com/shorts/xyz", "https://youtube.com/watch?v=xyz"),
    ("https://m.facebook.com/events/123/?ref=share&mibextid=1", "https://facebook.com/events/123"),
    ("https://example.com/event?utm_source=ig&id=5", "https://example.com/event?id=5"),
    ("https://example.com/a?b=2&a=1#tickets", "https://example.com/a?a=1&b=2"),
])
def test_normalize_url(raw: str, clean: str) -> None:
    assert normalize_url(raw) == clean


def test_non_web_text_is_left_alone() -> None:
    assert normalize_url("not a link") == "not a link"
    assert normalize_url("mailto:me@example.com") == "mailto:me@example.com"


@pytest.mark.parametrize(("url", "platform"), [
    ("https://instagram.com/p/x", Platform.INSTAGRAM),
    ("https://vm.tiktok.com/abc", Platform.TIKTOK),
    ("https://x.com/a/status/1", Platform.X),
    ("https://facebook.com/events/1", Platform.FACEBOOK),
    ("https://youtube.com/watch?v=1", Platform.YOUTUBE),
    ("https://ticketsasa.com/events/1", Platform.WEB),
])
def test_detect_platform(url: str, platform: Platform) -> None:
    assert detect_platform(url) is platform
