"""Request and change helpers shared by the ``test_schedule_changes*`` modules."""

import datetime
import zoneinfo

from django.utils import timezone

from soccer.schedule import changes as schedule_changes
from soccer.schedule.changes import ScheduleChange, ScheduleChangeError
from soccer.schedule.warnings import OFF_GRID
from tests.helpers import change

MIN = datetime.timedelta(minutes=1)


def _seven_oclock_now(tournament):
    """Put the tournament in the time zone where it is 07:xx now, today being its day, so the
    real clock gives the "from now" warnings. Returns the minutes from now until 09:00."""
    now = timezone.now()
    offset = (7 - now.astimezone(datetime.UTC).hour + 12) % 24 - 12
    name = "Etc/GMT" if offset == 0 else f"Etc/GMT{'-' if offset > 0 else '+'}{abs(offset)}"
    local = now.astimezone(zoneinfo.ZoneInfo(name))
    change(tournament, timezone=name, start_date=local.date(), end_date=local.date())
    return (9 * 60) - (local.hour * 60 + local.minute)


def slot_change(match, field, start, *, version=None, refs=None):
    return ScheduleChange(match, match.version if version is None else version, start, field, refs)


def change_schedule(changes, *, confirmed_kinds=(), **kwargs):
    """``change_schedule`` for tests that place matches between the league's grid points because
    another rule is their subject: the off-grid warning counts as confirmed."""
    try:
        return schedule_changes.change_schedule(
            changes, confirmed_kinds={*confirmed_kinds, OFF_GRID}, **kwargs
        )
    except ScheduleChangeError as error:
        error.confirm_kinds -= {OFF_GRID}
        raise
