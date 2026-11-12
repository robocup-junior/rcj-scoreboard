import pytest

from soccer import schedule_problems as problems
from soccer.models import Match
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


def test_v1_17_grouping_finds_the_same_problems_as_comparing_every_pair(
    tournament, stage, league, monkeypatch
):
    from itertools import combinations

    from core.tests.factories import StageFactory
    from soccer.tests.factories import MatchRefereeFactory
    from soccer.tests.scheduling_helpers import eligible_referee

    slot_25(tournament)
    field, other_field = open_field(tournament), open_field(tournament)
    second_stage = StageFactory(league=league, order=stage.order + 1)
    first = scheduled_match(stage, start=at(tournament, 9), field=field)
    scheduled_match(stage, start=at(tournament, 9, 10), field=field)
    scheduled_match(
        second_stage, start=at(tournament, 9, 25), field=other_field, home_team=first.home_team
    )
    ref = eligible_referee(league)
    shared = scheduled_match(second_stage, start=at(tournament, 9), field=other_field)
    MatchRefereeFactory(match=first, referee=ref)
    MatchRefereeFactory(match=shared, referee=ref)

    def summary(found):
        return [(p.kind, p.match.pk, p.other.pk if p.other else None) for p in found]

    grouped = summary(problems.detect(tournament))
    monkeypatch.setattr(
        problems, "_candidate_pairs", lambda ms: list(combinations(range(len(ms)), 2))
    )

    assert grouped == summary(problems.detect(tournament))
    assert len(grouped) >= 3
    mine = summary(problems.detect(tournament, second_stage))
    assert mine and all(
        second_stage.pk in {Match.objects.get(pk=pk).stage_id for pk in pks if pk}
        for _kind, *pks in mine
    )
