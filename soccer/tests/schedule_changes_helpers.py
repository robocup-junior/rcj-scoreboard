"""Request and change helpers shared by the ``test_schedule_changes*`` modules."""

import datetime

from django.urls import reverse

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


def data(match, field, *, hour=10, **kwargs):
    return {
        "version": match.version,
        "scheduled_start": at(match.stage.league.tournament, hour).strftime("%Y-%m-%dT%H:%M"),
        "field": field.pk,
        **kwargs,
    }


def change(match, field, start, *, version=None, refs=None):
    return ScheduleChange(match, match.version if version is None else version, start, field, refs)
