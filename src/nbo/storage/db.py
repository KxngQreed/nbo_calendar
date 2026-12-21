"""SQLite store: the lead queue, events, run history and AI spend.

One file, no server. WAL mode lets the always-on Telegram listener and the scheduled
pipeline use it at the same time. Every method opens its own short connection, so the
store is safe to share between worker threads.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from nbo.core.models import Event, LeadState, RawLead, utcnow
from nbo.utils.masking import mask

SCHEMA_VERSION = 2

# Each step upgrades an existing database by one version. Never edit a step once released:
# add a new one instead, so every laptop's database upgrades the same way.
_MIGRATIONS: dict[int, list[str]] = {
    2: [
        "ALTER TABLE leads ADD COLUMN file_fingerprints TEXT NOT NULL DEFAULT '[]'",
        "ALTER TABLE leads ADD COLUMN media_urls TEXT NOT NULL DEFAULT '[]'",
        "ALTER TABLE leads ADD COLUMN external_key TEXT",
        "CREATE INDEX IF NOT EXISTS idx_leads_external_key ON leads(external_key)",
    ],
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS leads (
    id            TEXT PRIMARY KEY,
    content_hash  TEXT NOT NULL UNIQUE,
    received_at   TEXT NOT NULL,
    source        TEXT NOT NULL,
    platform      TEXT NOT NULL,
    sender_id     TEXT,
    chat_id       TEXT,
    text          TEXT NOT NULL DEFAULT '',
    urls          TEXT NOT NULL DEFAULT '[]',
    file_paths    TEXT NOT NULL DEFAULT '[]',
    state         TEXT NOT NULL,
    attempts      INTEGER NOT NULL DEFAULT 0,
    last_error    TEXT,
    event_id      TEXT,
    locked_at     TEXT,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_leads_state ON leads(state, received_at);

CREATE TABLE IF NOT EXISTS events (
    id              TEXT PRIMARY KEY,
    status          TEXT NOT NULL,
    start_datetime  TEXT NOT NULL,
    title           TEXT NOT NULL,
    data            TEXT NOT NULL,
    notion_page_id  TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_start ON events(start_datetime);

CREATE TABLE IF NOT EXISTS runs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    kind         TEXT NOT NULL,
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    status       TEXT NOT NULL,
    stats        TEXT NOT NULL DEFAULT '{}',
    error        TEXT
);

CREATE TABLE IF NOT EXISTS ai_usage (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    at             TEXT NOT NULL,
    lead_id        TEXT,
    model          TEXT NOT NULL,
    input_tokens   INTEGER NOT NULL,
    output_tokens  INTEGER NOT NULL,
    cost_usd       REAL NOT NULL
);
"""


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


@dataclass
class RunRecord:
    id: int
    kind: str
    started_at: datetime
    finished_at: datetime | None
    status: str
    stats: dict[str, Any]
    error: str | None


class Store:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._migrate()

    # ── plumbing ──────────────────────────────────────────────────────────────

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """A short-lived connection. Commits on success, rolls back on error."""
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 30000")
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _migrate(self) -> None:
        conn = sqlite3.connect(self.path, timeout=30)
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(_SCHEMA)
            conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', '1')")
            conn.commit()
            row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
            version = int(row[0])
            for target in range(version + 1, SCHEMA_VERSION + 1):
                conn.execute("BEGIN")  # each upgrade step is all-or-nothing
                try:
                    for statement in _MIGRATIONS[target]:
                        conn.execute(statement)
                    conn.execute(
                        "UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(target),)
                    )
                    conn.execute("COMMIT")
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
        finally:
            conn.close()

    # ── leads (the queue) ─────────────────────────────────────────────────────

    def add_lead(self, lead: RawLead) -> bool:
        """Queue a lead. Returns False if the same content was already queued."""
        now = _iso(utcnow())
        with self.connect() as conn:
            cursor = conn.execute(
                """INSERT OR IGNORE INTO leads
                   (id, content_hash, received_at, source, platform, sender_id, chat_id, text,
                    urls, file_paths, file_fingerprints, media_urls, external_key, state,
                    attempts, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)""",
                (
                    lead.id,
                    lead.content_hash,
                    _iso(lead.received_at),
                    lead.source,
                    lead.platform.value,
                    lead.sender_id,
                    lead.chat_id,
                    lead.text,
                    json.dumps(lead.urls),
                    json.dumps(lead.file_paths),
                    json.dumps(lead.file_fingerprints),
                    json.dumps(lead.media_urls),
                    lead.external_key,
                    LeadState.PENDING.value,
                    now,
                ),
            )
            return cursor.rowcount == 1

    def has_lead(self, lead: RawLead) -> bool:
        """Is the same content already queued (or already processed)?"""
        with self.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM leads WHERE content_hash = ?", (lead.content_hash,)
            ).fetchone()
        return row is not None

    def extend_lead(
        self,
        external_key: str,
        *,
        text: str = "",
        urls: list[str] | None = None,
        file_paths: list[str] | None = None,
        file_fingerprints: list[str] | None = None,
    ) -> bool:
        """Add more files/links/text to a still-pending lead (e.g. the next photo of an album).

        Returns False if there is no pending lead with that key.
        """
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM leads WHERE external_key = ? AND state = ? LIMIT 1",
                (external_key, LeadState.PENDING.value),
            ).fetchone()
            if row is None:
                return False

            def merged(column: str, extra: list[str] | None) -> str:
                values = json.loads(row[column])
                return json.dumps(values + [v for v in extra or [] if v not in values])

            new_text = row["text"]
            if text and text not in new_text:
                new_text = f"{new_text}\n\n{text}".strip()
            conn.execute(
                """UPDATE leads SET text = ?, urls = ?, file_paths = ?, file_fingerprints = ?,
                   updated_at = ? WHERE id = ?""",
                (
                    new_text,
                    merged("urls", urls),
                    merged("file_paths", file_paths),
                    merged("file_fingerprints", file_fingerprints),
                    _iso(utcnow()),
                    row["id"],
                ),
            )
            return True

    def recent_leads(self, limit: int = 20) -> list[RawLead]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM leads ORDER BY received_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._row_to_lead(row) for row in rows]

    def claim_next(self) -> RawLead | None:
        """Take the oldest pending lead and mark it processing, so no other worker takes it."""
        with self.connect() as conn:
            row = conn.execute(
                "SELECT id FROM leads WHERE state = ? ORDER BY received_at LIMIT 1",
                (LeadState.PENDING.value,),
            ).fetchone()
            if row is None:
                return None
            now = _iso(utcnow())
            conn.execute(
                """UPDATE leads SET state = ?, attempts = attempts + 1, locked_at = ?,
                   updated_at = ? WHERE id = ?""",
                (LeadState.PROCESSING.value, now, now, row["id"]),
            )
            lead_row = conn.execute("SELECT * FROM leads WHERE id = ?", (row["id"],)).fetchone()
            return self._row_to_lead(lead_row)

    def finish_lead(
        self, lead_id: str, state: LeadState, *, event_id: str | None = None
    ) -> None:
        """Record the outcome of a successfully handled lead (done, needs_review, needs_media)."""
        with self.connect() as conn:
            conn.execute(
                """UPDATE leads SET state = ?, event_id = COALESCE(?, event_id), last_error = NULL,
                   locked_at = NULL, updated_at = ? WHERE id = ?""",
                (state.value, event_id, _iso(utcnow()), lead_id),
            )

    def fail_lead(self, lead_id: str, error: object, max_attempts: int) -> LeadState:
        """Record a failure. Retries automatically until max_attempts, then parks it as failed."""
        with self.connect() as conn:
            row = conn.execute("SELECT attempts FROM leads WHERE id = ?", (lead_id,)).fetchone()
            if row is None:
                raise KeyError(lead_id)
            state = LeadState.FAILED if row["attempts"] >= max_attempts else LeadState.PENDING
            conn.execute(
                """UPDATE leads SET state = ?, last_error = ?, locked_at = NULL, updated_at = ?
                   WHERE id = ?""",
                (state.value, mask(error)[:2000], _iso(utcnow()), lead_id),
            )
            return state

    def retry_failed(self, lead_ids: list[str] | None = None) -> int:
        """Put failed leads back in the queue with a fresh attempt count."""
        with self.connect() as conn:
            sql = "UPDATE leads SET state = ?, attempts = 0, updated_at = ? WHERE state = ?"
            params: list[Any] = [LeadState.PENDING.value, _iso(utcnow()), LeadState.FAILED.value]
            if lead_ids:
                sql += f" AND id IN ({','.join('?' * len(lead_ids))})"
                params.extend(lead_ids)
            return conn.execute(sql, params).rowcount

    def recover_stuck(self, older_than: timedelta = timedelta(minutes=30)) -> int:
        """Leads left 'processing' by a crashed run go back to pending (checkpoint recovery)."""
        cutoff = _iso(utcnow() - older_than)
        with self.connect() as conn:
            return conn.execute(
                """UPDATE leads SET state = ?, locked_at = NULL, updated_at = ?
                   WHERE state = ? AND (locked_at IS NULL OR locked_at < ?)""",
                (LeadState.PENDING.value, _iso(utcnow()), LeadState.PROCESSING.value, cutoff),
            ).rowcount

    def get_lead(self, lead_id: str) -> RawLead | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        return self._row_to_lead(row) if row else None

    def leads_in_state(self, state: LeadState, limit: int = 100) -> list[RawLead]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM leads WHERE state = ? ORDER BY received_at LIMIT ?",
                (state.value, limit),
            ).fetchall()
        return [self._row_to_lead(row) for row in rows]

    def lead_counts(self) -> dict[LeadState, int]:
        counts = dict.fromkeys(LeadState, 0)
        with self.connect() as conn:
            for row in conn.execute("SELECT state, COUNT(*) AS n FROM leads GROUP BY state"):
                counts[LeadState(row["state"])] = row["n"]
        return counts

    @staticmethod
    def _row_to_lead(row: sqlite3.Row) -> RawLead:
        return RawLead(
            id=row["id"],
            received_at=datetime.fromisoformat(row["received_at"]),
            source=row["source"],
            platform=row["platform"],
            sender_id=row["sender_id"],
            chat_id=row["chat_id"],
            text=row["text"],
            urls=json.loads(row["urls"]),
            file_paths=json.loads(row["file_paths"]),
            file_fingerprints=json.loads(row["file_fingerprints"]),
            media_urls=json.loads(row["media_urls"]),
            external_key=row["external_key"],
            state=LeadState(row["state"]),
            attempts=row["attempts"],
            last_error=row["last_error"],
            event_id=row["event_id"],
        )

    # ── events ────────────────────────────────────────────────────────────────

    def upsert_event(self, event: Event) -> bool:
        """Insert or update an event by its ID. Returns True if it was new."""
        now = _iso(utcnow())
        with self.connect() as conn:
            existed = conn.execute("SELECT 1 FROM events WHERE id = ?", (event.id,)).fetchone()
            conn.execute(
                """INSERT INTO events (id, status, start_datetime, title, data, created_at,
                                       updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET status = excluded.status,
                       start_datetime = excluded.start_datetime, title = excluded.title,
                       data = excluded.data, updated_at = excluded.updated_at""",
                (
                    event.id,
                    event.status.value,
                    _iso(event.start_datetime),
                    event.title,
                    event.model_dump_json(),
                    now,
                    now,
                ),
            )
            return existed is None

    def get_event(self, event_id: str) -> Event | None:
        with self.connect() as conn:
            row = conn.execute("SELECT data FROM events WHERE id = ?", (event_id,)).fetchone()
        return Event.model_validate_json(row["data"]) if row else None

    def event_status_counts(self) -> dict[str, int]:
        with self.connect() as conn:
            rows = conn.execute("SELECT status, COUNT(*) AS n FROM events GROUP BY status")
            return {row["status"]: row["n"] for row in rows}

    def upcoming_event_count(self, now: datetime | None = None) -> int:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM events WHERE start_datetime >= ? AND status NOT IN "
                "('rejected', 'cancelled', 'past')",
                (_iso(now or utcnow()),),
            ).fetchone()
        return int(row["n"])

    # ── runs ──────────────────────────────────────────────────────────────────

    def start_run(self, kind: str) -> int:
        with self.connect() as conn:
            cursor = conn.execute(
                "INSERT INTO runs (kind, started_at, status) VALUES (?, ?, 'running')",
                (kind, _iso(utcnow())),
            )
            return int(cursor.lastrowid or 0)

    def finish_run(
        self, run_id: int, status: str, stats: dict[str, Any], error: object | None = None
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE runs SET finished_at = ?, status = ?, stats = ?, error = ? WHERE id = ?",
                (
                    _iso(utcnow()),
                    status,
                    json.dumps(stats),
                    mask(error)[:2000] if error is not None else None,
                    run_id,
                ),
            )

    def last_run(self, kind: str | None = None) -> RunRecord | None:
        sql = "SELECT * FROM runs"
        params: tuple[Any, ...] = ()
        if kind:
            sql += " WHERE kind = ?"
            params = (kind,)
        with self.connect() as conn:
            row = conn.execute(sql + " ORDER BY id DESC LIMIT 1", params).fetchone()
        if row is None:
            return None
        return RunRecord(
            id=row["id"],
            kind=row["kind"],
            started_at=datetime.fromisoformat(row["started_at"]),
            finished_at=datetime.fromisoformat(row["finished_at"]) if row["finished_at"] else None,
            status=row["status"],
            stats=json.loads(row["stats"]),
            error=row["error"],
        )

    # ── AI spend ──────────────────────────────────────────────────────────────

    def record_ai_usage(
        self,
        *,
        model: str,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float,
        lead_id: str | None = None,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO ai_usage (at, lead_id, model, input_tokens, output_tokens, cost_usd)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (_iso(utcnow()), lead_id, model, input_tokens, output_tokens, cost_usd),
            )

    def ai_spend_since(self, since: datetime) -> float:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0) AS total FROM ai_usage WHERE at >= ?",
                (_iso(since),),
            ).fetchone()
        return float(row["total"])

    # ── small key/value settings (e.g. Telegram offset) ───────────────────────

    def get_meta(self, key: str) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO meta(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
