import pytest
from django.utils import timezone

from soccer.models import Match
from soccer.schedule import problems
from soccer.tests.calendar_moves_helpers import run_variants
from soccer.tests.scheduling_helpers import at, open_field, scheduled_match, slot_25

pytestmark = pytest.mark.django_db


def _detects_overlaps_rest_and_feeder_order(tournament, stage):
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


def _a_clean_schedule_has_no_problems(tournament, stage):
    slot_25(tournament)
    field = open_field(tournament)
    scheduled_match(stage, start=at(tournament, 9), field=field)
    scheduled_match(stage, start=at(tournament, 9, 25), field=field)
    assert problems.detect(tournament) == []


def _v3_12_an_event_for_both_teams_of_a_match_is_one_problem(tournament, stage):
    from core.models import TeamEvent

    slot_25(tournament)
    match = scheduled_match(stage, start=at(tournament, 9), field=open_field(tournament))
    event = TeamEvent.objects.create(
        tournament=tournament,
        name="Photo",
        kind="interview",
        starts_at=at(tournament, 9),
        ends_at=at(tournament, 9, 15),
        published_at=timezone.now(),
    )
    event.teams.set([match.home_team, match.away_team])
    found = [p for p in problems.detect(tournament) if p.kind == problems.TEAM_EVENT_OVERLAP]
    assert len(found) == 1 and found[0].match.pk == match.pk


def _v1_17_grouping_finds_the_same_problems_as_comparing_every_pair(
    tournament, stage, league, monkeypatch
):
    from itertools import combinations

    from core.tests.factories import StageFactory
    from soccer.schedule.occupancy import team_clash
    from soccer.schedule.timing import match_span, rest_gap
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

    def every_pair(matches, keys_of):
        gap = rest_gap(league)
        return [
            (a, b, clash)
            for a, b in combinations(matches, 2)
            if set(keys_of(a)) & set(keys_of(b))
            and (clash := team_clash(match_span(a), match_span(b), gap))
        ]

    grouped = summary(problems.detect(tournament))
    monkeypatch.setattr(problems, "_close_pairs", every_pair)

    assert grouped == summary(problems.detect(tournament))
    assert len(grouped) >= 3
    mine = summary(problems.detect(tournament, second_stage))
    assert mine and all(
        second_stage.pk in {Match.objects.get(pk=pk).stage_id for pk in pks if pk}
        for _kind, *pks in mine
    )


def test_schedule_problems(tournament, stage, league, monkeypatch):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            _detects_overlaps_rest_and_feeder_order,
            _a_clean_schedule_has_no_problems,
            _v3_12_an_event_for_both_teams_of_a_match_is_one_problem,
            _v1_17_grouping_finds_the_same_problems_as_comparing_every_pair,
        ],
        tournament=tournament,
        stage=stage,
        league=league,
        monkeypatch=monkeypatch,
    )
