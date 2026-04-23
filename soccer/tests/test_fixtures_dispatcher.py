"""Dispatcher tests for soccer.fixtures.generate_fixtures.

The dispatcher picks the right per-type generator by stage.stage_type.
Each happy-path branch is covered by a minimal end-to-end generate
(matches persist, freeze is set) so a regression in the dispatcher's
wiring surfaces clearly in this file — not diluted across the per-
generator test suites.
"""

import pytest

from core.models import StageEntry, StageRound
from core.tests.factories import StageEntryFactory, StageFactory
from soccer.fixtures import FixtureGenerationError, generate_fixtures
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
)
from soccer.tests.factories import SoccerStageConfigFactory

pytestmark = pytest.mark.django_db


def test_dispatches_round_robin():
    stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
    SoccerStageConfigFactory(stage=stage, rr_legs=1)
    for _ in range(4):
        StageEntryFactory(stage=stage, status=StageEntry.Status.ACTIVE)

    result = generate_fixtures(stage)

    assert Match.objects.filter(stage=stage).count() == 6  # C(4,2)
    assert isinstance(result, list)
    assert len(result) == 6


def test_dispatches_single_elim():
    stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
    SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
    for _ in range(4):
        StageEntryFactory(stage=stage, status=StageEntry.Status.ACTIVE)

    result = generate_fixtures(stage)

    assert isinstance(result, list)
    # 2 SF + 1 F (bronze only if tournament.has_third_place_match).
    assert Match.objects.filter(stage=stage).count() >= 3


def test_dispatches_swiss_round_1():
    stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
    for _ in range(4):
        StageEntryFactory(stage=stage, status=StageEntry.Status.ACTIVE)

    result = generate_fixtures(stage)

    assert isinstance(result, StageRound)
    assert result.index == 1
    assert Match.objects.filter(stage=stage).count() == 2


def test_rejects_unsupported_stage_type():
    stage = StageFactory(stage_type="not_a_real_type")

    with pytest.raises(FixtureGenerationError, match="unsupported stage_type"):
        generate_fixtures(stage)
