"""Match numbers and codes are unique per tournament, held by the database too (ST-128)."""

import pytest
from django.db import IntegrityError

from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
)
from soccer.fixtures.generate import generate_fixtures
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SWISS, Match
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory, report_match
from tests.facets import cases, facet

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def _stage(league, order, stage_type=STAGE_TYPE_ROUND_ROBIN, *, groups=(None,), teams=3, **config):
    stage = StageFactory(league=league, order=order, stage_type=stage_type)
    SoccerStageConfigFactory(stage=stage, **config)
    for group in groups:
        for seed in range(1, teams + 1):
            StageEntryFactory(stage=stage, group=group, seed=seed)
    return stage


def _swiss_round(stage):
    """Draw the next Swiss round and play it, so the round after can be drawn."""
    round_ = generate_fixtures(stage).round
    for match in round_.matches.filter(is_bye=False):
        report_match(match, 2, 1)


def _identifiers(tournament):
    """``(number, code)`` of every match of ``tournament``, checked to be unique."""
    rows = list(
        Match.objects.filter(stage__league__tournament=tournament).values_list(
            "tournament_id", "number", "code", "is_bye"
        )
    )
    assert {row[0] for row in rows} == {tournament.pk}
    numbers = sorted(number for _, number, _, is_bye in rows if not is_bye)
    # Every match got a fresh number, so they run 1..n without a gap or a repeat.
    assert numbers == list(range(1, len(numbers) + 1))
    assert all(number is None for _, number, _, is_bye in rows if is_bye)
    codes = [code for _, _, code, _ in rows]
    assert len(codes) == len(set(codes))
    return {(number, code) for _, number, code, _ in rows}


def facet_swiss_then_a_group_phase_then_a_second_round_robin_never_collide():
    league = LeagueFactory()
    swiss = _stage(league, 1, STAGE_TYPE_SWISS, teams=5, swiss_rounds=3)
    group_phase = _stage(league, 2, groups=(1, 2), teams=3)
    second_round_robin = _stage(league, 3, teams=3, rr_legs=2)
    # The later stages are drawn while the Swiss is still running, so their numbers interleave.
    _swiss_round(swiss)
    generate_fixtures(group_phase)
    _swiss_round(swiss)
    generate_fixtures(second_round_robin)
    generate_fixtures(_stage(LeagueFactory(tournament=league.tournament), 3))
    _swiss_round(swiss)

    identifiers = _identifiers(league.tournament)
    # 5 teams: 2 matches and a bye a round; 2 groups of 3: 3 each; 3 teams twice: 6; and 3 in
    # the other league.
    assert len(identifiers) == 3 * 3 + 2 * 3 + 6 + 3


def facet_another_tournament_reuses_the_same_numbers_and_codes():
    stages = [_stage(LeagueFactory(abbrev="SX"), 1) for _ in range(2)]
    for stage in stages:
        generate_fixtures(stage)

    first, second = (_identifiers(stage.league.tournament) for stage in stages)
    assert first == second


def facet_the_database_refuses_a_duplicate_in_another_stage_of_the_tournament(field):
    league = LeagueFactory()
    taken = MatchFactory(stage=StageFactory(league=league))
    row = MatchFactory.build(
        stage=StageFactory(league=league), tournament=league.tournament, code="free", number=999
    )
    setattr(row, field, getattr(taken, field))
    # bulk_create skips save() and its friendly check, so only the database stands in the way.
    with pytest.raises(IntegrityError):
        Match.objects.bulk_create([row])


@pytest.mark.django_db
def test_scenarios(request):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
    with facet(request):  # swiss_then_a_group_phase_then_a_second_round_robin_never_collide
        facet_swiss_then_a_group_phase_then_a_second_round_robin_never_collide()
    with facet(request):  # another_tournament_reuses_the_same_numbers_and_codes
        facet_another_tournament_reuses_the_same_numbers_and_codes()
    for p0 in cases("field", ["number", "code"]):
        with facet(request):  # the_database_refuses_a_duplicate_in_another_stage_of_the_tournament
            facet_the_database_refuses_a_duplicate_in_another_stage_of_the_tournament(**p0)
