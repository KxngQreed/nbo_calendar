"""Start, stop and check the background Telegram listener.

`nbo listener start` launches `python -m nbo listener run` as a separate background
process (no window on Windows) and writes its process ID to data/listener.pid.
`nbo listener stop` ends it. The listener writes a heartbeat to the database every
~25 seconds, so `nbo status` can tell a working listener from a stuck one.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import psutil
from loguru import logger

from nbo.core.errors import NboError
from nbo.core.paths import Paths
from nbo.core.settings import Settings
from nbo.listener.telegram import HEARTBEAT_KEY, STOP_KEY, heartbeat_age
from nbo.storage.db import Store

STALE_AFTER_SECONDS = 120  # no heartbeat for this long = stuck or offline


def pid_file(paths: Paths) -> Path:
    return paths.data_dir / "listener.pid"


def _is_listener(process: psutil.Process) -> bool:
    try:
        command = " ".join(process.cmdline()).lower()
    except (psutil.Error, OSError):
        return False
    return "listener" in command and "nbo" in command


def running_process(paths: Paths) -> psutil.Process | None:
    """The listener's process, if one is running for this folder."""
    file = pid_file(paths)
    try:
        pid = int(file.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    try:
        process = psutil.Process(pid)
        if process.is_running() and process.status() != psutil.STATUS_ZOMBIE \
                and _is_listener(process):
            return process
    except psutil.Error:
        pass
    file.unlink(missing_ok=True)  # left over from a crash or a restart
    return None


@dataclass
class ListenerState:
    running: bool
    pid: int | None = None
    started_at: datetime | None = None
    heartbeat_seconds: float | None = None

    @property
    def stale(self) -> bool:
        return self.running and (
            self.heartbeat_seconds is None or self.heartbeat_seconds > STALE_AFTER_SECONDS)


def state(settings: Settings, store: Store | None = None) -> ListenerState:
    store = store or Store(settings.paths.database)
    process = running_process(settings.paths)
    age = heartbeat_age(store)
    if process is None:
        return ListenerState(False, heartbeat_seconds=age)
    started = datetime.fromtimestamp(process.create_time()).astimezone()
    return ListenerState(True, process.pid, started, age)


def write_pid(paths: Paths) -> None:
    paths.data_dir.mkdir(parents=True, exist_ok=True)
    pid_file(paths).write_text(str(os.getpid()), encoding="utf-8")


def clear_pid(paths: Paths) -> None:
    file = pid_file(paths)
    try:
        if int(file.read_text(encoding="utf-8").strip()) == os.getpid():
            file.unlink()
    except (OSError, ValueError):
        pass


def _python_for_background() -> str:
    """On Windows, pythonw.exe runs without opening a console window."""
    exe = Path(sys.executable)
    if os.name == "nt":
        windowless = exe.with_name("pythonw.exe")
        if windowless.exists():
            return str(windowless)
    return str(exe)


def start_background(settings: Settings, wait_seconds: float = 4) -> ListenerState:
    """Launch the listener in the background and check it stays up."""
    settings.secrets.require("telegram_bot_token", "telegram_group_id")
    paths = settings.paths
    existing = running_process(paths)
    if existing is not None:
        return state(settings)
    paths.ensure()
    store = Store(paths.database)
    store.set_meta(STOP_KEY, "0")
    command = [_python_for_background(), "-m", "nbo", "listener", "run"]
    env = {**os.environ, "NBO_HOME": str(paths.home), "PYTHONIOENCODING": "utf-8"}
    options: dict[str, object] = {}
    if os.name == "nt":
        options["creationflags"] = (
            subprocess.DETACHED_PROCESS  # type: ignore[attr-defined,unused-ignore]
            | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined,unused-ignore]
            | subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined,unused-ignore]
        )
    else:
        options["start_new_session"] = True
    logger.info("Starting the listener: {}", command)
    process = subprocess.Popen(  # noqa: S603 - our own interpreter and module
        command, cwd=paths.home, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options,  # type: ignore[call-overload]
    )
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise NboError(
                "The listener stopped straight after starting.",
                hint=f"Run `nbo listener run` to see why, or check "
                f"{paths.logs_dir / 'nbo-listener.log'}.",
            )
        time.sleep(0.25)
    return state(settings, store)


def stop(settings: Settings, timeout: float = 10) -> bool:
    """Stop the background listener. Returns False if it wasn't running."""
    paths = settings.paths
    process = running_process(paths)
    store = Store(paths.database)
    if process is None:
        return False
    store.set_meta(STOP_KEY, "1")  # a polite request; it's checked between polls
    try:
        process.terminate()  # a long poll can take 25s, so don't wait for it to notice
        process.wait(timeout=timeout)
    except psutil.TimeoutExpired:
        process.kill()
    except psutil.NoSuchProcess:
        pass
    pid_file(paths).unlink(missing_ok=True)
    store.set_meta(HEARTBEAT_KEY, "")
    return True
