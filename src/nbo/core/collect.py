"""`nbo collect`: ask every switched-on source (RSS, websites…) for new leads and queue them."""

from __future__ import annotations

from dataclasses import dataclass, field

from loguru import logger

from nbo.core.ingest import QueueResult, queue_leads
from nbo.core.registry import PluginContext, Source, load_enabled
from nbo.core.settings import Settings
from nbo.storage.db import Store


@dataclass
class SourceReport:
    name: str
    added: int = 0
    duplicates: int = 0
    problems: list[str] = field(default_factory=list)
    crashed: bool = False


@dataclass
class CollectReport:
    sources: list[SourceReport] = field(default_factory=list)
    dry_run: bool = False

    @property
    def added(self) -> int:
        return sum(item.added for item in self.sources)

    @property
    def duplicates(self) -> int:
        return sum(item.duplicates for item in self.sources)

    @property
    def problem_count(self) -> int:
        return sum(len(item.problems) + item.crashed for item in self.sources)


def run_collect(settings: Settings, *, dry_run: bool = False) -> CollectReport:
    """Run each source in turn. One broken source never stops the others."""
    settings.paths.ensure()
    store = Store(settings.paths.database)
    ctx = PluginContext(settings, store, dry_run=dry_run)
    report = CollectReport(dry_run=dry_run)
    run_id = None if dry_run else store.start_run("collect")
    for plugin in load_enabled("sources", ctx):
        assert isinstance(plugin, Source)
        item = SourceReport(plugin.name)
        result = QueueResult()
        try:
            result = queue_leads(store, list(plugin.collect()), dry_run=dry_run)
        except Exception:
            logger.exception("Source '{}' crashed", plugin.name)
            item.crashed = True
            item.problems.append("It stopped with an unexpected error (details in the log).")
        item.added, item.duplicates = len(result.added), len(result.duplicates)
        item.problems = plugin.problems + item.problems
        report.sources.append(item)
        logger.info("Source {}: {} new, {} already seen, {} problem(s)",
                    item.name, item.added, item.duplicates, len(item.problems))
    if run_id is not None:
        status = "ok" if not any(s.crashed for s in report.sources) else "partial"
        store.finish_run(run_id, status, {
            "added": report.added,
            "duplicates": report.duplicates,
            "problems": report.problem_count,
        })
    return report
