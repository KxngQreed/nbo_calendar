"""Plugin system: every stage is built from small, swappable plugins.

To add one: create a file in the right `nbo/plugins/<kind>/` folder, subclass the base class
below, decorate it with `@register`, and add its `name` to config.yaml. See
docs/ADDING_A_PLUGIN.md.
"""

from __future__ import annotations

import importlib
import pkgutil
from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Literal, TypeVar

from nbo.core.errors import ConfigError
from nbo.core.models import Event, RawLead

if TYPE_CHECKING:
    from nbo.core.health import CheckResult
    from nbo.core.settings import Settings
    from nbo.storage.db import Store

PluginKind = Literal["sources", "extractors", "sinks", "renderers", "notifiers"]
PLUGIN_KINDS: tuple[PluginKind, ...] = ("sources", "extractors", "sinks", "renderers", "notifiers")


@dataclass
class PluginContext:
    """What every plugin receives: settings, the store, and whether this is a dry run."""

    settings: Settings
    store: Store
    dry_run: bool = False


class Plugin(ABC):
    name: ClassVar[str]
    kind: ClassVar[PluginKind]
    description: ClassVar[str] = ""
    #: Secrets (from .env) this plugin needs, e.g. ("notion_api_key",).
    required_secrets: ClassVar[tuple[str, ...]] = ()

    def __init__(self, ctx: PluginContext) -> None:
        self.ctx = ctx

    def health_checks(self) -> list[CheckResult]:
        """Optional: checks shown by `nbo doctor` (e.g. 'can I reach my API?')."""
        return []


class Source(Plugin):
    """Finds new leads, e.g. Telegram messages, RSS items or web pages."""

    kind: ClassVar[PluginKind] = "sources"

    def __init__(self, ctx: PluginContext) -> None:
        super().__init__(ctx)
        #: Plain-English notes about things that went wrong (e.g. "a feed couldn't be read").
        #: A source should note a problem and carry on rather than stop the whole collection.
        self.problems: list[str] = []

    @abstractmethod
    def collect(self) -> Iterable[RawLead]: ...


@dataclass
class TextChunk:
    origin: str  # e.g. "caption", "page_text", "transcript", "ocr"
    text: str


@dataclass
class ExtractionContext:
    """What the extractors have gathered about one lead so far."""

    lead: RawLead
    texts: list[TextChunk] = field(default_factory=list)
    images: list[Path] = field(default_factory=list)
    videos: list[Path] = field(default_factory=list)
    event: Event | None = None
    warnings: list[str] = field(default_factory=list)


class Extractor(Plugin):
    """Reads a lead (page text, poster, video…) and adds what it finds to the context."""

    kind: ClassVar[PluginKind] = "extractors"

    def applies_to(self, lead: RawLead) -> bool:
        return True

    @abstractmethod
    def extract(self, context: ExtractionContext) -> None: ...


@dataclass
class SinkResult:
    created: bool
    reference: str | None = None  # e.g. the Notion page URL


class Sink(Plugin):
    """Saves events somewhere: Notion, a CSV file, a calendar file…"""

    kind: ClassVar[PluginKind] = "sinks"

    @abstractmethod
    def upsert(self, event: Event) -> SinkResult: ...


class Renderer(Plugin):
    """Turns events into graphics or files for publishing."""

    kind: ClassVar[PluginKind] = "renderers"

    @abstractmethod
    def render(self, events: list[Event], audience: str, out_dir: Path) -> list[Path]: ...


class Notifier(Plugin):
    """Sends status messages, e.g. the run report to the team's Telegram group."""

    kind: ClassVar[PluginKind] = "notifiers"

    @abstractmethod
    def notify(self, message: str) -> None: ...


_BASES: dict[PluginKind, type[Plugin]] = {
    "sources": Source,
    "extractors": Extractor,
    "sinks": Sink,
    "renderers": Renderer,
    "notifiers": Notifier,
}

_REGISTRY: dict[PluginKind, dict[str, type[Plugin]]] = {kind: {} for kind in PLUGIN_KINDS}
_discovered = False

P = TypeVar("P", bound=type[Plugin])


def register(cls: P) -> P:
    """Class decorator that makes a plugin available under its `name`."""
    kind = cls.kind
    if not isinstance(getattr(cls, "name", None), str) or not cls.name:
        raise TypeError(f"{cls.__name__} needs a `name` class attribute")
    if not issubclass(cls, _BASES[kind]):
        raise TypeError(f"{cls.__name__} must subclass {_BASES[kind].__name__}")
    existing = _REGISTRY[kind].get(cls.name)
    if existing is not None and existing is not cls:
        raise TypeError(f"Two {kind} plugins are both called '{cls.name}'")
    _REGISTRY[kind][cls.name] = cls
    return cls


def discover() -> None:
    """Import every module under nbo.plugins so their @register decorators run."""
    global _discovered
    if _discovered:
        return
    for kind in PLUGIN_KINDS:
        package = importlib.import_module(f"nbo.plugins.{kind}")
        for module in pkgutil.iter_modules(package.__path__):
            if not module.name.startswith("_"):
                importlib.import_module(f"{package.__name__}.{module.name}")
    _discovered = True


def available(kind: PluginKind) -> dict[str, type[Plugin]]:
    discover()
    return dict(_REGISTRY[kind])


def validate_enabled(enabled: dict[PluginKind, list[str]]) -> list[str]:
    """Return a friendly problem description for each unknown plugin name in config.yaml."""
    discover()
    problems = []
    for kind, names in enabled.items():
        for name in names:
            if name not in _REGISTRY[kind]:
                options = ", ".join(sorted(_REGISTRY[kind])) or "none installed yet"
                problems.append(f"plugins → {kind}: '{name}' doesn't exist (available: {options})")
    return problems


def load_enabled(kind: PluginKind, ctx: PluginContext) -> list[Plugin]:
    """Create the plugins switched on in config.yaml, in the order listed there."""
    names: list[str] = getattr(ctx.settings.config.plugins, kind)
    problems = validate_enabled({kind: names})
    if problems:
        raise ConfigError("\n".join(problems), hint="Fix the plugin names in config.yaml.")
    return [_REGISTRY[kind][name](ctx) for name in names]
