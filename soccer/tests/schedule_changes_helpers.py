"""Request and change helpers shared by the ``test_schedule_changes*`` modules."""

import datetime
import zoneinfo

import pytest
from django.urls import reverse
from django.utils import timezone

from soccer.schedule.changes import ScheduleChange
from soccer.tests.scheduling_helpers import at

MIN = datetime.timedelta(minutes=1)


def url(match):
    return reverse(
        "soccer:match_schedule",
        kwargs={"slug": match.stage.league.tournament.slug, "number": match.number},
    )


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


@pytest.fixture
def seven_oclock(tournament):
    """:func:`_seven_oclock_now` before anything is built on the tournament's day."""
    return _seven_oclock_now(tournament)


def data(match, field, *, hour=10, **kwargs):
    return {
        "version": match.version,
        "scheduled_start": at(match.stage.league.tournament, hour).strftime("%Y-%m-%dT%H:%M"),
        "field": field.pk,
        **kwargs,
    }


def change(match, field, start, *, version=None, refs=None):
    return ScheduleChange(match, match.version if version is None else version, start, field, refs)
