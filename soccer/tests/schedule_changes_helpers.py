"""Request and change helpers shared by the ``test_schedule_changes*`` modules."""

import datetime
import zoneinfo

from django.urls import reverse
from django.utils import timezone

from soccer.schedule import changes as schedule_changes
from soccer.schedule.changes import ScheduleChange, ScheduleChangeError
from soccer.schedule.warnings import OFF_GRID

MIN = datetime.timedelta(minutes=1)


def stage_url(stage):
    return reverse(
        "soccer:stage_schedule",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )


def _seven_oclock_now(tournament):
    """Put the tournament in the time zone where it is 07:xx now, today being its day, so the
    real clock gives the "from now" warnings. Returns the minutes from now until 09:00."""
    now = timezone.now()
    offset = (7 - now.astimezone(datetime.UTC).hour + 12) % 24 - 12
    name = "Etc/GMT" if offset == 0 else f"Etc/GMT{'-' if offset > 0 else '+'}{abs(offset)}"
    local = now.astimezone(zoneinfo.ZoneInfo(name))
    tournament.timezone = name
    tournament.start_date = tournament.end_date = local.date()
    tournament.save()
    return (9 * 60) - (local.hour * 60 + local.minute)


def change(match, field, start, *, version=None, refs=None):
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
