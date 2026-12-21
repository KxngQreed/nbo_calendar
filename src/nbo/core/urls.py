"""Clean up links so the same post shared in different ways counts as one.

Instagram, TikTok, X and others add tracking codes to shared links (?igsh=…, ?si=…,
?utm_source=…), and the same post can have several addresses (instagram.com/reel/ID and
instagram.com/p/ID, twitter.com and x.com). `normalize_url` reduces them to one form.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from nbo.core.models import Platform

# Query parameters that only track who shared what; removing them never changes the page.
_TRACKING_PARAMS = {
    "igsh", "igshid", "img_index", "si", "s", "t", "fbclid", "gclid", "mibextid", "ref",
    "ref_src", "ref_url", "rdid", "share_id", "share_app_id", "sender_device", "sender_web_id",
    "is_from_webapp", "is_copy_url", "_r", "_t", "feature", "app", "utm_id",
}

_HOST_ALIASES = {
    "twitter.com": "x.com",
    "mobile.twitter.com": "x.com",
    "m.facebook.com": "facebook.com",
    "web.facebook.com": "facebook.com",
    "fb.com": "facebook.com",
    "m.youtube.com": "youtube.com",
    "music.youtube.com": "youtube.com",
    "vm.tiktok.com": "vm.tiktok.com",  # short links: kept (they redirect to the real post)
}

_PLATFORMS = [
    ("instagram.com", Platform.INSTAGRAM),
    ("tiktok.com", Platform.TIKTOK),
    ("x.com", Platform.X),
    ("facebook.com", Platform.FACEBOOK),
    ("fb.me", Platform.FACEBOOK),
    ("youtube.com", Platform.YOUTUBE),
    ("youtu.be", Platform.YOUTUBE),
]


def _host(netloc: str) -> str:
    host = netloc.lower().split("@")[-1].split(":")[0]
    host = host.removeprefix("www.")
    return _HOST_ALIASES.get(host, host)


def normalize_url(url: str) -> str:
    """One canonical form per page. Returns the input unchanged if it isn't a web link."""
    url = url.strip()
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
        return url
    host = _host(parts.netloc)
    path = re.sub(r"/{2,}", "/", parts.path or "/")

    if host == "instagram.com":
        # /reel/ID, /reels/ID, /tv/ID and /<user>/p/ID are all the same post as /p/ID.
        match = re.search(r"/(?:p|reels?|tv)/([A-Za-z0-9_-]+)", path)
        if match:
            path = f"/p/{match.group(1)}"
    elif host == "youtu.be":
        host, path = "youtube.com", "/watch"
        parts = parts._replace(query=f"v={parts.path.strip('/')}&{parts.query}")
    elif host == "youtube.com" and path.startswith("/shorts/"):
        path, video_id = "/watch", path.split("/")[2] if path.count("/") >= 2 else ""
        parts = parts._replace(query=f"v={video_id}&{parts.query}")

    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=False)
        if key.lower() not in _TRACKING_PARAMS and not key.lower().startswith("utm_")
    ]
    if host == "facebook.com" and "/events/" in path:
        query = []  # event pages carry only tracking parameters
    path = path.rstrip("/") or "/"
    return urlunsplit(("https", host, path, urlencode(sorted(query)), ""))


def detect_platform(url: str) -> Platform:
    """Which platform a link belongs to (WEB for ordinary websites)."""
    host = _host(urlsplit(url.strip()).netloc) if "://" in url else ""
    for domain, platform in _PLATFORMS:
        if host == domain or host.endswith("." + domain):
            return platform
    return Platform.WEB
