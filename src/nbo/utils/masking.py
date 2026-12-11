"""Hide secrets in any text before it is logged, stored or shown.

Telegram bot URLs contain the bot token, and HTTP error messages include the URL, so every
error string must go through `mask()` before it leaves the program.
"""

from __future__ import annotations

import re
import threading

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\d{6,12}:[A-Za-z0-9_-]{30,}"), "<telegram-token>"),
    (re.compile(r"sk-ant-[A-Za-z0-9_-]{8,}"), "<anthropic-key>"),
    (re.compile(r"\b(?:secret|ntn)_[A-Za-z0-9]{20,}"), "<notion-key>"),
    (re.compile(r"(?i)(authorization:\s*bearer\s+)[^\s'\"]+"), r"\1<hidden>"),
]

_known_secrets: set[str] = set()
_lock = threading.Lock()


def register_secret(value: str | None) -> None:
    """Remember an exact secret value so it is masked even if it matches no pattern."""
    if value and len(value) >= 8:
        with _lock:
            _known_secrets.add(value)


def mask(text: object) -> str:
    """Return `text` as a string with every known secret replaced by a placeholder."""
    result = str(text)
    with _lock:
        secrets = sorted(_known_secrets, key=len, reverse=True)
    for secret in secrets:
        result = result.replace(secret, "<hidden>")
    for pattern, replacement in _PATTERNS:
        result = pattern.sub(replacement, result)
    return result


def preview(secret: str | None) -> str:
    """Show only the last 4 characters, e.g. '••••a1b2', so users can tell keys apart."""
    if not secret:
        return "not set"
    return "••••" + secret[-4:] if len(secret) > 8 else "••••"
