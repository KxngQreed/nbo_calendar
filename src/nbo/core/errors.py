"""Errors that carry a plain-English message and a suggested fix for the user."""

from __future__ import annotations


class NboError(Exception):
    """An expected problem the user can fix. Shown as a friendly panel, never as a traceback."""

    def __init__(self, message: str, hint: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint


class ConfigError(NboError):
    """Missing or invalid settings in .env or config.yaml."""


class ServiceError(NboError):
    """An outside service (Telegram, Notion, Anthropic) refused or failed a request."""
