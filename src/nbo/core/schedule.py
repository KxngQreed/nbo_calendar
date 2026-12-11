"""Work out the next scheduled run and describe the schedule in plain words."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from nbo.core.settings import ScheduleConfig

_DAY_INDEX = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
_DAY_NAMES = ["Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays", "Sundays"]


def next_run(schedule: ScheduleConfig, tz: ZoneInfo, now: datetime | None = None) -> datetime:
    """The next time the pipeline is due, in the given timezone."""
    current = (now or datetime.now(tz)).astimezone(tz)
    wanted = {_DAY_INDEX[day] for day in schedule.days}
    for offset in range(8):
        day = current + timedelta(days=offset)
        candidate = day.replace(hour=schedule.hour, minute=schedule.minute, second=0, microsecond=0)
        if candidate.weekday() in wanted and candidate > current:
            return candidate
    raise AssertionError("unreachable: at least one day is always configured")


def describe(schedule: ScheduleConfig) -> str:
    """e.g. 'Mondays and Thursdays at 6:00 AM'."""
    days = sorted({_DAY_INDEX[day] for day in schedule.days})
    names = [_DAY_NAMES[day] for day in days]
    joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    hour = schedule.hour % 12 or 12
    suffix = "AM" if schedule.hour < 12 else "PM"
    return f"{joined} at {hour}:{schedule.minute:02d} {suffix}"
