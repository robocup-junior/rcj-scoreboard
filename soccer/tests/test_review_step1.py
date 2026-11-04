"""Regression tests for the step 1 (Scheduling) review findings, 2026-11-04 (V1-n)."""

import pytest
from django.urls import reverse

from core.models import Stage, StageRound
from core.tests.factories import StageFactory
from soccer.models import STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS, Match, SoccerStageConfig
from soccer.services.stage_source import expected_team_ids, source_has_results, source_is_complete
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory
from soccer.tests.test_auto_seed import _source, _target
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


def test_v1_2_expected_team_ids_follow_the_receiving_stages_place_range():
    source, teams = _source(8)
    target = _target(source, size=4, takes_from_place=5, takes_to_place=8)
    ids, found_source = expected_team_ids(Stage.objects.get(pk=target.pk))
    assert found_source == source
    assert ids == {team.pk for team in teams[4:8]}


def test_v1_3_unpaired_planned_swiss_rows_do_not_block_an_early_end():
    source, _teams = _source(4)
    with unlogged_writes("test data: turn the round robin source into a Swiss stage"):
        Stage.objects.filter(pk=source.pk).update(stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfig.objects.filter(stage=source).update(rr_legs=None, swiss_rounds=3)
    source = Stage.objects.get(pk=source.pk)
    paired = StageRound.objects.create(stage=source, index=1)
    with unlogged_writes("test data: put the played matches into round 1"):
        Match.objects.filter(stage=source).update(stage_round=paired)
    for index in (2, 3):  # planned ahead, never paired
        planned = StageRound.objects.create(stage=source, index=index, paired_at=None)
        MatchFactory(stage=source, stage_round=planned, home_team=None, away_team=None)
    assert source_has_results(source)
    assert source_is_complete(source)


def test_v1_4_reset_to_source_ignores_rows_planned_ahead(host_client, league):
    first = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=1)
    SoccerStageConfigFactory(stage=first, se_bracket_size=4)
    MatchFactory(
        stage=first,
        home_team=None,
        away_team=None,
        home_placeholder="Seed 1",
        away_placeholder="Seed 4",
    )
    url = reverse(
        "tournament:entry_populate_from_source",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": first.pk},
    )

    assert host_client.get(url).status_code == 200  # the confirm page, not "unfreeze it first"

    MatchFactory(stage=first)  # a real fixture: now it refuses
    assert host_client.get(url).status_code == 302
