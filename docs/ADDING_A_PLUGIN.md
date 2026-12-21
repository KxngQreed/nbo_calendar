# Adding a plugin

Every stage of Live In NBO is built from plugins. Adding one takes **one file, one class and one line of config**.

| Kind | Folder | Base class | Method to write |
|---|---|---|---|
| Source (finds leads) | `src/nbo/plugins/sources/` | `Source` | `collect(self) -> Iterable[RawLead]` |
| Extractor (reads a lead) | `src/nbo/plugins/extractors/` | `Extractor` | `extract(self, context: ExtractionContext) -> None` |
| Sink (saves events) | `src/nbo/plugins/sinks/` | `Sink` | `upsert(self, event: Event) -> SinkResult` |
| Renderer (makes graphics) | `src/nbo/plugins/renderers/` | `Renderer` | `render(self, events, audience, out_dir) -> list[Path]` |
| Notifier (sends reports) | `src/nbo/plugins/notifiers/` | `Notifier` | `notify(self, message: str) -> None` |

## Example: a CSV sink

**1. Create `src/nbo/plugins/sinks/csv_export.py`:**

```python
from __future__ import annotations

import csv
from typing import ClassVar

from nbo.core.models import Event
from nbo.core.registry import Sink, SinkResult, register


@register
class CsvSink(Sink):
    name: ClassVar[str] = "csv"                      # the name used in config.yaml
    description: ClassVar[str] = "Appends events to data/exports/events.csv"

    def upsert(self, event: Event) -> SinkResult:
        path = self.ctx.settings.paths.exports_dir / "events.csv"
        if self.ctx.dry_run:                         # every plugin must respect dry runs
            return SinkResult(created=False, reference=str(path))
        new_file = not path.exists()
        with path.open("a", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            if new_file:
                writer.writerow(["id", "title", "start", "venue"])
            writer.writerow([event.id, event.title, event.start_datetime.isoformat(),
                             event.venue_name or ""])
        return SinkResult(created=True, reference=str(path))
```

**2. Switch it on in `config.yaml`:**

```yaml
plugins:
  sinks: [jsonl, csv]
```

**3. Check it:** run `nbo doctor`. A typo in the name shows up there, along with the list of available plugins.


## Writing a source

Sources find leads (links, text, files) for the queue. See `plugins/sources/rss.py` and `web.py`.

- Yield `RawLead`s; `nbo collect` queues them and skips any it has seen before.
- Pass links through `clean_urls()` (from `nbo.core.ingest`) so the same post shared in different
  ways is recognised as a repeat.
- When one feed or page fails, add a plain-English note to `self.problems` and carry on. Don't
  raise: one broken website shouldn't stop the others. (If a source does crash, `nbo collect`
  logs it and moves on to the next source.)
- In a dry run (`self.ctx.dry_run`), don't save anything, including "last seen" markers.
- Images found online go in `media_urls`; they're downloaded later, only if needed.

## What a plugin gets

`self.ctx` is a `PluginContext` with:

- `self.ctx.settings.config`: everything in config.yaml
- `self.ctx.settings.secrets.get("notion_api_key")`: private keys from .env
- `self.ctx.settings.paths`: data, media, exports and logs folders
- `self.ctx.store`: the SQLite store (queue, events, AI spend)
- `self.ctx.dry_run`: `True` means show what would happen, change nothing

## Rules every plugin follows

1. **Respect `dry_run`.** Never write to Notion, Canva, Telegram or files when it's `True`.
2. **Never put raw error text in front of users.** Raise `ServiceError("plain message", hint="what to do")` from `nbo.core.errors`, and pass anything you log through `nbo.utils.masking.mask()`.
3. **Set a timeout on every network call** (use `settings.config.pipeline.request_timeout_seconds`).
4. **Need a key?** List it in `required_secrets = ("notion_api_key",)`, and add it to `.env.example` and the setup wizard.
5. **Optional self-check:** override `health_checks()` to return `CheckResult`s, which `nbo doctor` then shows.
6. **Add a test** in `tests/` that uses saved sample data, never the live service.
