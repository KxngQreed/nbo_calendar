"""Saves events to data/exports/events.jsonl, one JSON object per line.

A simple, always-available sink: a local backup of every event, and an example to copy
when writing a new sink.
"""

from __future__ import annotations

import json
import threading
from typing import ClassVar

from nbo.core.models import Event
from nbo.core.registry import Sink, SinkResult, register

_lock = threading.Lock()


@register
class JsonlSink(Sink):
    name: ClassVar[str] = "jsonl"
    description: ClassVar[str] = "Local backup: every event in data/exports/events.jsonl"

    def upsert(self, event: Event) -> SinkResult:
        path = self.ctx.settings.paths.exports_dir / "events.jsonl"
        if self.ctx.dry_run:
            return SinkResult(created=False, reference=str(path))
        path.parent.mkdir(parents=True, exist_ok=True)
        created = self.ctx.store.get_event(event.id) is None
        with _lock, path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event.model_dump(mode="json"), ensure_ascii=False) + "\n")
        return SinkResult(created=created, reference=str(path))
