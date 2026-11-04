"""Regression tests for the step 1 (Scheduling) review findings, 2026-11-04 (V1-n)."""

import pytest

from core.models import Stage, StageRound
from soccer.models import STAGE_TYPE_SWISS, Match, SoccerStageConfig
from soccer.services.stage_source import expected_team_ids, source_has_results, source_is_complete
from soccer.tests.factories import MatchFactory
from soccer.tests.test_auto_seed import _source, _target
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


def test_v1_2_expected_team_ids_follow_the_receiving_stages_place_range():
    source, teams = _source(8)
    target = _target(source, size=4, takes_from_place=5, takes_to_place=8)
    ids, found_source = expected_team_ids(Stage.objects.get(pk=target.pk))
    assert found_source == source
    assert ids == {team.pk for team in teams[4:8]}
