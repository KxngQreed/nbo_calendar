from datetime import datetime

from nbo.core.models import NAIROBI
from nbo.core.schedule import describe, next_run
from nbo.core.settings import ScheduleConfig

SCHEDULE = ScheduleConfig(days=["mon", "thu"], time="06:00")


def test_next_run_later_this_week() -> None:
    thursday_10am = datetime(2026, 12, 10, 10, 0, tzinfo=NAIROBI)
    assert next_run(SCHEDULE, NAIROBI, thursday_10am) == datetime(2026, 12, 14, 6, 0,
                                                                   tzinfo=NAIROBI)


def test_next_run_same_day_before_time() -> None:
    thursday_5am = datetime(2026, 12, 10, 5, 0, tzinfo=NAIROBI)
    assert next_run(SCHEDULE, NAIROBI, thursday_5am) == datetime(2026, 12, 10, 6, 0,
                                                                  tzinfo=NAIROBI)


def test_next_run_exactly_at_time_moves_on() -> None:
    monday_6am = datetime(2026, 12, 14, 6, 0, tzinfo=NAIROBI)
    assert next_run(SCHEDULE, NAIROBI, monday_6am).day == 17


def test_describe() -> None:
    assert describe(SCHEDULE) == "Mondays and Thursdays at 6:00 AM"
    assert describe(ScheduleConfig(days=["sun"], time="18:30")) == "Sundays at 6:30 PM"
    assert describe(ScheduleConfig(days=["fri", "mon", "wed"], time="00:05")) == (
        "Mondays, Wednesdays and Fridays at 12:05 AM"
    )
