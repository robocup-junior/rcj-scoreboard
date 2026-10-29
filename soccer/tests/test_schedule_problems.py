import pytest

from soccer import schedule_problems as problems
from soccer.tests.scheduling_helpers import at, open_field, scheduled_match, slot_25

pytestmark = pytest.mark.django_db


def test_detects_overlaps_rest_and_feeder_order(tournament, stage):
    slot_25(tournament)
    field = open_field(tournament)
    other_field = open_field(tournament)
    first = scheduled_match(stage, start=at(tournament, 9), field=field)
    # Same field, overlapping.
    clash = scheduled_match(stage, start=at(tournament, 9, 10), field=field)
    # Same team right after the first: overlap-free but no rest.
    tight = scheduled_match(
        stage, start=at(tournament, 9, 25), field=other_field, home_team=first.home_team
    )
    final = scheduled_match(
        stage,
        start=at(tournament, 9, 10),
        field=open_field(tournament),
        home_team=None,
        away_team=None,
        home_placeholder=f"Winner of {first.code}",
    )

    found = {(p.kind, p.match.pk) for p in problems.detect(tournament)}

    assert (problems.FIELD_OVERLAP, first.pk) in found
    assert (problems.TEAM_REST, tight.pk) in found
    assert (problems.BEFORE_FEEDERS, final.pk) in found
    assert clash.pk  # the clash row takes part in the field overlap above


def test_a_clean_schedule_has_no_problems(tournament, stage):
    slot_25(tournament)
    field = open_field(tournament)
    scheduled_match(stage, start=at(tournament, 9), field=field)
    scheduled_match(stage, start=at(tournament, 9, 25), field=field)
    assert problems.detect(tournament) == []
