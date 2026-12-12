"""Helpers shared between tests, moved out of ``test_ripple``."""

import datetime

import pytest
from django.urls import reverse

from soccer.tests.scheduling_helpers import at, open_field, scheduled_match, slot_25


def _url(stage):
    return reverse(
        "soccer:stage_ripple",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )


@pytest.fixture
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


def _select(matches):
    return {m.pk: m.version for m in matches}
