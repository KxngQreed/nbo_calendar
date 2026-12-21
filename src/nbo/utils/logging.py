"""Logging: short, readable messages on screen; full JSON details in log files.

Each process (cli, listener, pipeline) writes its own file, logs/nbo-<process>.log,
rotated at midnight and kept for 30 days. Separate files avoid Windows file-locking problems
when the listener and the pipeline run at the same time. Every line passes through `mask()`.
"""

from __future__ import annotations

import logging
import logging.handlers
import sys
from pathlib import Path

from loguru import logger

from nbo.utils.masking import mask


class _MaskingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = mask(record.getMessage())
        record.args = None
        return True


_configured_file: Path | None = None


def setup_logging(logs_dir: Path, process: str = "cli", console_level: str = "WARNING") -> Path:
    """Configure logging once per process. Returns the log file path."""
    global _configured_file
    logger.remove()

    def console_sink(message: object) -> None:
        sys.stderr.write(mask(message))

    # Under pythonw.exe (the background listener on Windows) there is no console at all.
    if sys.stderr is not None:
        logger.add(
            console_sink,
            level=console_level,
            format="<dim>{time:HH:mm:ss}</dim> <level>{level: <8}</level> {message}",
            colorize=sys.stderr.isatty(),
            backtrace=False,
            diagnose=False,  # never print variable values (they could hold secrets)
        )

    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = logs_dir / f"nbo-{process}.log"
    handler = logging.handlers.TimedRotatingFileHandler(
        log_file, when="midnight", backupCount=30, encoding="utf-8", delay=True
    )
    handler.addFilter(_MaskingFilter())
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.add(handler, level="DEBUG", serialize=True, backtrace=True, diagnose=False)

    _configured_file = log_file
    return log_file


def current_log_file() -> Path | None:
    return _configured_file
