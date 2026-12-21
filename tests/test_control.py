from __future__ import annotations

import os
import sqlite3
import sys
import time

import pytest

from nbo.core.errors import ConfigError
from nbo.core.paths import Paths
from nbo.core.settings import Settings
from nbo.listener import control
from nbo.listener.telegram import HEARTBEAT_KEY
from nbo.storage.db import _SCHEMA, Store


def test_old_pid_file_is_cleaned_up(paths: Paths) -> None:
    control.pid_file(paths).write_text("999999999", encoding="utf-8")
    assert control.running_process(paths) is None
    assert not control.pid_file(paths).exists()


def test_state_running_and_stale(settings: Settings, store: Store,
                                 monkeypatch: pytest.MonkeyPatch) -> None:
    control.write_pid(settings.paths)
    monkeypatch.setattr(control, "_is_listener", lambda process: True)
    state = control.state(settings, store)
    assert state.running and state.pid == os.getpid() and state.stale
    from nbo.core.models import utcnow
    store.set_meta(HEARTBEAT_KEY, utcnow().isoformat())
    assert not control.state(settings, store).stale
    control.clear_pid(settings.paths)
    assert not control.pid_file(settings.paths).exists()


def test_start_needs_telegram_keys(settings: Settings) -> None:
    with pytest.raises(ConfigError):
        control.start_background(settings)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process handling in CI")
def test_background_start_and_stop(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    """A real background listener: with no internet it keeps retrying until stopped."""
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:" + "A" * 35)
    monkeypatch.setenv("TELEGRAM_GROUP_ID", "-100500")
    # Send the child's requests to a closed local port, so it's "offline" and keeps retrying.
    for name in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    settings = Settings.load(paths)
    state = control.start_background(settings, wait_seconds=2)
    try:
        assert state.running and state.pid
        assert control.start_background(settings, wait_seconds=0).pid == state.pid  # no twin
    finally:
        assert control.stop(settings) is True
    deadline = time.monotonic() + 5
    while control.running_process(paths) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert control.running_process(paths) is None
    assert control.stop(settings) is False


def test_version_1_database_is_upgraded(paths: Paths) -> None:
    conn = sqlite3.connect(paths.database)
    conn.executescript(_SCHEMA)
    conn.execute("INSERT INTO meta VALUES ('schema_version', '1')")
    conn.execute(
        """INSERT INTO leads (id, content_hash, received_at, source, platform, text, urls,
           file_paths, state, updated_at) VALUES ('old1', 'h', '2026-12-01T00:00:00+00:00',
           'manual', 'web', 'hi', '["https://a.example"]', '[]', 'pending',
           '2026-12-01T00:00:00+00:00')""")
    conn.commit()
    conn.close()
    store = Store(paths.database)
    lead = store.get_lead("old1")
    assert lead is not None and lead.urls == ["https://a.example"]
    assert lead.file_fingerprints == [] and lead.external_key is None
    assert store.get_meta("schema_version") == "2"
    Store(paths.database)  # opening again changes nothing
    assert store.get_meta("schema_version") == "2"
