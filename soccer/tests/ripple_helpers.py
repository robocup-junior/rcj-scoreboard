"""Matches for a shift to collide with, shared by the ripple and the calendar shift tests."""

import datetime

from soccer.tests.scheduling_helpers import at, open_field, scheduled_match, slot_25


def chain(tournament, stage):
    """Three back-to-back matches on one field, 09:00, 09:25, 09:50 (no rest rule)."""
    slot_25(tournament)
    template = tournament.schedule_template
    template.grid_anchor = datetime.time(9)
    template.rest_threshold_minutes = 0
    template.save(update_fields=["grid_anchor", "rest_threshold_minutes"])
    field = open_field(tournament, start=datetime.time(9), end=datetime.time(13))
    return [
        scheduled_match(stage, sequence=i + 1, start=at(tournament, 9, 25 * i), field=field)
        for i in range(3)
    ]


def versions(matches):
    """The selection a shift takes: ``{match pk: version}``."""
    return {m.pk: m.version for m in matches}
