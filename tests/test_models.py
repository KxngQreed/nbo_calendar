from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from pydantic import ValidationError

from nbo.core.models import NAIROBI, Event, Price, RawLead, find_urls, make_event_id


def event(**overrides: object) -> Event:
    data: dict[str, object] = {"title": "Sondeka Festival",
                               "start_datetime": datetime(2026, 12, 19, 20, 0),
                               "venue_name": "KICC"}
    data.update(overrides)
    return Event.model_validate(data)


def test_times_without_timezone_are_nairobi_time() -> None:
    assert event().start_datetime.tzinfo == NAIROBI


def test_id_ignores_case_punctuation_and_filler_words() -> None:
    a = make_event_id("The Sondeka Festival!", datetime(2026, 12, 19, 20), "KICC")
    b = make_event_id("sondeka  festival", datetime(2026, 12, 19, 14), "kicc.")
    assert a == b


def test_id_changes_with_date_or_venue() -> None:
    base = make_event_id("Sondeka", datetime(2026, 12, 19), "KICC")
    assert base != make_event_id("Sondeka", datetime(2026, 12, 20), "KICC")
    assert base != make_event_id("Sondeka", datetime(2026, 12, 19), "Alchemist")


def test_event_gets_id_automatically() -> None:
    assert len(event().id) == 16


def test_end_before_start_is_rejected() -> None:
    with pytest.raises(ValidationError, match="ends before it starts"):
        event(end_datetime=datetime(2026, 12, 19, 18, 0))


def test_about_is_trimmed_to_300_characters() -> None:
    about = event(about="word " * 100).about
    assert about is not None and len(about) <= 300 and about.endswith("…")


def test_lists_are_deduplicated() -> None:
    e = event(performers=["Nviiri", "nviiri ", "Bensoul", ""])
    assert e.performers == ["Nviiri", "Bensoul"]


def test_free_event_starts_at_zero() -> None:
    assert Price(is_free=True).starting_kes == 0


def test_event_round_trips_through_json() -> None:
    e = event(end_datetime=datetime(2026, 12, 19, 20) + timedelta(hours=5))
    assert Event.model_validate_json(e.model_dump_json()) == e


def test_find_urls_strips_trailing_punctuation() -> None:
    text = "See https://instagram.com/p/abc123/, and (https://tickets.co.ke/e?id=5). Again https://instagram.com/p/abc123/"
    assert find_urls(text) == ["https://instagram.com/p/abc123/", "https://tickets.co.ke/e?id=5"]


def test_same_links_make_the_same_lead() -> None:
    a = RawLead(text="check this", urls=["https://x.com/a", "https://x.com/b"])
    b = RawLead(text="another comment", urls=["https://x.com/b", "https://x.com/a"])
    assert a.content_hash == b.content_hash
    assert a.id != b.id


def test_empty_lead() -> None:
    assert RawLead().is_empty
    assert not RawLead(text="Gig on Friday").is_empty
