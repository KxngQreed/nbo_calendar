from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import datetime
from typing import ClassVar

import pytest

from nbo.core.errors import ConfigError
from nbo.core.models import Event, RawLead
from nbo.core.registry import (
    PluginContext,
    Sink,
    Source,
    available,
    load_enabled,
    register,
    validate_enabled,
)
from nbo.core.settings import Settings
from nbo.storage.db import Store


def test_built_in_plugins_are_discovered() -> None:
    assert "jsonl" in available("sinks")
    assert "console" in available("notifiers")


def test_unknown_plugin_name_is_explained() -> None:
    problems = validate_enabled({"sinks": ["notion-typo"]})
    assert problems and "notion-typo" in problems[0] and "jsonl" in problems[0]


def test_load_enabled_raises_friendly_error(settings: Settings, store: Store) -> None:
    settings.config.plugins.sinks = ["nope"]
    with pytest.raises(ConfigError, match="nope"):
        load_enabled("sinks", PluginContext(settings, store))


def test_register_rejects_wrong_base_class() -> None:
    class Confused(Source):
        name: ClassVar[str] = "confused-test"
        kind = "sinks"  # claims to be a sink but doesn't subclass Sink

        def collect(self) -> Iterable[RawLead]:
            return []

    with pytest.raises(TypeError, match="must subclass Sink"):
        register(Confused)


def test_register_rejects_duplicate_names() -> None:
    class First(Source):
        name: ClassVar[str] = "duplicate-test"

        def collect(self) -> Iterable[RawLead]:
            return []

    class Second(Source):
        name: ClassVar[str] = "duplicate-test"

        def collect(self) -> Iterable[RawLead]:
            return []

    register(First)
    with pytest.raises(TypeError, match="both called"):
        register(Second)


def test_new_plugin_is_one_class_plus_one_config_line(settings: Settings, store: Store) -> None:
    @register
    class MemorySink(Sink):
        name: ClassVar[str] = "memory-test"
        saved: ClassVar[list[str]] = []

        def upsert(self, event):  # type: ignore[no-untyped-def]
            self.saved.append(event.title)
            from nbo.core.registry import SinkResult
            return SinkResult(created=True)

    settings.config.plugins.sinks = ["memory-test"]
    (sink,) = load_enabled("sinks", PluginContext(settings, store))
    sink.upsert(Event(title="Test", start_datetime=datetime(2026, 12, 12)))  # type: ignore[attr-defined]
    assert MemorySink.saved == ["Test"]


def test_jsonl_sink_writes_and_respects_dry_run(settings: Settings, store: Store) -> None:
    event = Event(title="Kenya Comedy Night", start_datetime=datetime(2026, 12, 12, 19))
    out = settings.paths.exports_dir / "events.jsonl"

    (dry,) = load_enabled("sinks", PluginContext(settings, store, dry_run=True))
    dry.upsert(event)  # type: ignore[attr-defined]
    assert not out.exists()

    (sink,) = load_enabled("sinks", PluginContext(settings, store))
    result = sink.upsert(event)  # type: ignore[attr-defined]
    assert result.created
    assert json.loads(out.read_text(encoding="utf-8").strip())["title"] == "Kenya Comedy Night"
