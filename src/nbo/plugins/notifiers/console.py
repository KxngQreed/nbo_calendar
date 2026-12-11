"""Writes notifications to the log file (and the screen when running with --verbose).

Useful for dry runs and testing before the Telegram notifier is switched on.
"""

from __future__ import annotations

from typing import ClassVar

from loguru import logger

from nbo.core.registry import Notifier, register


@register
class ConsoleNotifier(Notifier):
    name: ClassVar[str] = "console"
    description: ClassVar[str] = "Writes run reports to the log"

    def notify(self, message: str) -> None:
        logger.info("Notification: {}", message)
