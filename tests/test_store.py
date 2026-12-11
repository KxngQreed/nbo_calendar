from __future__ import annotations

import sqlite3
import threading
from datetime import UTC, datetime, timedelta

from nbo.core.models import Event, EventStatus, LeadState, RawLead
from nbo.storage.db import Store


def lead(n: int) -> RawLead:
    return RawLead(text=f"lead {n}", urls=[f"https://example.com/{n}"],
                   received_at=datetime(2026, 12, 1, tzinfo=UTC) + timedelta(minutes=n))


def test_duplicate_content_is_queued_once(store: Store) -> None:
    assert store.add_lead(lead(1)) is True
    assert store.add_lead(RawLead(text="again", urls=["https://example.com/1"])) is False
    assert store.lead_counts()[LeadState.PENDING] == 1


def test_claim_takes_oldest_and_marks_it_processing(store: Store) -> None:
    store.add_lead(lead(2))
    store.add_lead(lead(1))
    claimed = store.claim_next()
    assert claimed is not None and claimed.text == "lead 1"
    assert claimed.state is LeadState.PROCESSING and claimed.attempts == 1
    assert store.lead_counts()[LeadState.PROCESSING] == 1


def test_claim_on_empty_queue(store: Store) -> None:
    assert store.claim_next() is None


def test_failures_retry_then_park(store: Store) -> None:
    store.add_lead(lead(1))
    states = []
    for _ in range(3):
        claimed = store.claim_next()
        assert claimed is not None
        states.append(store.fail_lead(claimed.id, "boom", max_attempts=3))
    assert states == [LeadState.PENDING, LeadState.PENDING, LeadState.FAILED]
    assert store.claim_next() is None


def test_failure_message_is_masked(store: Store) -> None:
    store.add_lead(lead(1))
    claimed = store.claim_next()
    assert claimed is not None
    token = "123456789:AAH-abcdefghijklmnopqrstuvwxyz012345"
    store.fail_lead(claimed.id, f"error for url https://api.telegram.org/bot{token}/x", 3)
    saved = store.get_lead(claimed.id)
    assert saved is not None and saved.last_error and token not in saved.last_error


def test_retry_failed_resets_attempts(store: Store) -> None:
    store.add_lead(lead(1))
    claimed = store.claim_next()
    assert claimed is not None
    store.fail_lead(claimed.id, "boom", max_attempts=1)
    assert store.retry_failed() == 1
    again = store.claim_next()
    assert again is not None and again.attempts == 1


def test_finish_lead_records_event(store: Store) -> None:
    store.add_lead(lead(1))
    claimed = store.claim_next()
    assert claimed is not None
    store.finish_lead(claimed.id, LeadState.DONE, event_id="abc")
    saved = store.get_lead(claimed.id)
    assert saved is not None and saved.state is LeadState.DONE and saved.event_id == "abc"


def test_stuck_leads_are_recovered(store: Store) -> None:
    store.add_lead(lead(1))
    claimed = store.claim_next()
    assert claimed is not None
    assert store.recover_stuck(older_than=timedelta(hours=1)) == 0  # still fresh
    assert store.recover_stuck(older_than=timedelta(seconds=-1)) == 1
    assert store.lead_counts()[LeadState.PENDING] == 1


def test_parallel_workers_never_claim_the_same_lead(store: Store) -> None:
    for n in range(40):
        store.add_lead(lead(n))
    claimed: list[str] = []
    lock = threading.Lock()

    def worker() -> None:
        while (item := store.claim_next()) is not None:
            with lock:
                claimed.append(item.id)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(claimed) == 40 == len(set(claimed))


def test_upsert_event(store: Store) -> None:
    event = Event(title="Blankets & Wine", start_datetime=datetime(2026, 12, 6, 12))
    assert store.upsert_event(event) is True
    event.status = EventStatus.APPROVED
    assert store.upsert_event(event) is False
    saved = store.get_event(event.id)
    assert saved is not None and saved.status is EventStatus.APPROVED
    assert store.event_status_counts() == {"approved": 1}


def test_upcoming_events_exclude_past_and_rejected(store: Store) -> None:
    now = datetime(2026, 12, 10, tzinfo=UTC)
    store.upsert_event(Event(title="Future", start_datetime=datetime(2026, 12, 20)))
    store.upsert_event(Event(title="Old", start_datetime=datetime(2026, 11, 1)))
    store.upsert_event(Event(title="No", start_datetime=datetime(2026, 12, 21),
                             status=EventStatus.REJECTED))
    assert store.upcoming_event_count(now) == 1


def test_runs_and_ai_spend(store: Store) -> None:
    run_id = store.start_run("pipeline")
    store.finish_run(run_id, "ok", {"new_events": 3})
    last = store.last_run("pipeline")
    assert last is not None and last.status == "ok" and last.stats == {"new_events": 3}
    store.record_ai_usage(model="m", input_tokens=10, output_tokens=5, cost_usd=0.25)
    store.record_ai_usage(model="m", input_tokens=10, output_tokens=5, cost_usd=0.5)
    assert store.ai_spend_since(datetime(2000, 1, 1, tzinfo=UTC)) == 0.75


def test_meta_and_wal_mode(store: Store) -> None:
    store.set_meta("telegram_offset", "41")
    store.set_meta("telegram_offset", "42")
    assert store.get_meta("telegram_offset") == "42"
    with sqlite3.connect(store.path) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
