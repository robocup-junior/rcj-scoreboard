"""The guard every fixture generator shares: no regenerating over existing matches."""

import pytest

from soccer.fixtures import FixtureGenerationError, generate_fixtures
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, Match
from soccer.tests.factories import make_soccer_stage

pytestmark = pytest.mark.django_db

# stage_type -> (type-label in the refusal, config field, a different type)
# Swiss generates round by round, so "already has matches" is not a refusal there.
one_shot_types = pytest.mark.parametrize(
    "stage_type", [STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM]
)


@one_shot_types
def test_refuses_to_regenerate_over_existing_matches(stage_type):
    stage, _ = make_soccer_stage(stage_type, entries=2)
    generate_fixtures(stage)
    count = Match.objects.filter(stage=stage).count()
    with pytest.raises(FixtureGenerationError, match="already has"):
        generate_fixtures(stage)
    assert Match.objects.filter(stage=stage).count() == count
