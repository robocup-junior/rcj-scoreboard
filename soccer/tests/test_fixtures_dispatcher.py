"""``generate_fixtures`` dispatch plus the guards every generator shares."""

from unittest import mock

import pytest

from core.models import Stage
from core.tests.factories import StageFactory
from soccer.fixtures import FixtureGenerationError, generate_fixtures
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
    SoccerStageConfig,
)
from soccer.tests.factories import make_soccer_stage
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db

# stage_type -> (type-label in the refusal, config field, a different type)
TYPES = {
    STAGE_TYPE_ROUND_ROBIN: ("round-robin", "rr_legs", STAGE_TYPE_SWISS),
    STAGE_TYPE_SWISS: ("Swiss", "swiss_rounds", STAGE_TYPE_ROUND_ROBIN),
    STAGE_TYPE_SINGLE_ELIM: ("single-elim", "se_bracket_size", STAGE_TYPE_ROUND_ROBIN),
}


def test_the_guards_refuse_a_bad_type_a_missing_config_and_a_config_without_its_field():
    with pytest.raises(FixtureGenerationError, match="unsupported stage_type"):
        generate_fixtures(StageFactory(stage_type="not_a_real_type"))
    for stage_type, (label, field, other) in TYPES.items():
        # A stage of another type, checked on the locked row.
        stage, _ = make_soccer_stage(other, entries=4)
        stage.stage_type = stage_type  # stale in-memory value
        with pytest.raises(FixtureGenerationError, match=f"not a {label}"):
            generate_fixtures(stage)
        assert not Match.objects.filter(stage=stage).exists()
        with pytest.raises(FixtureGenerationError, match="no SoccerStageConfig"):
            generate_fixtures(StageFactory(stage_type=stage_type))
        # A config whose type field was nulled by an update: swap to another type field so the
        # exactly-one CheckConstraint still holds.
        stage, _ = make_soccer_stage(stage_type, entries=4)
        other_field = "swiss_rounds" if field != "swiss_rounds" else "rr_legs"
        with unlogged_writes("test data: a config no form would save"):
            SoccerStageConfig.objects.filter(stage=stage).update(**{field: None, other_field: 1})
        with pytest.raises(FixtureGenerationError, match=f"no {field}"):
            generate_fixtures(Stage.objects.get(pk=stage.pk))

    # The DB CHECK blocks an unsupported config value, so the config is faked in memory.
    stage, _ = make_soccer_stage(STAGE_TYPE_SINGLE_ELIM, entries=3)
    fake = mock.MagicMock(spec=stage.soccer_config, knockout_format="bracket", se_bracket_size=3)
    with (
        mock.patch.object(
            Stage, "soccer_config", new_callable=mock.PropertyMock, return_value=fake
        ),
        pytest.raises(FixtureGenerationError, match="not in"),
    ):
        generate_fixtures(stage)
