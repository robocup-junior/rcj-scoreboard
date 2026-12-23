"""``generate_fixtures`` dispatch plus the guards every generator shares."""

from unittest import mock

import pytest
from auditlog.models import LogEntry
from django.db.models import QuerySet

from core.models import Stage, StageRound
from core.tests.factories import StageFactory, UserFactory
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


def _created_matches(result):
    return list(result.matches.all()) if isinstance(result, StageRound) else result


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


@pytest.mark.sweep
def test_generating_locks_named_targets_logs_the_actor_and_refuses_to_regenerate():
    """A bare FOR UPDATE across a nullable outer join 500s on PostgreSQL; SQLite has no
    FOR UPDATE at all, so spy on the lock query's targets instead."""
    expected = {
        STAGE_TYPE_ROUND_ROBIN: ("self",),
        # The tournament row is locked first, by core.archive.lock_tournament.
        STAGE_TYPE_SINGLE_ELIM: ("self", "league"),
        STAGE_TYPE_SWISS: ("self", "league"),
    }
    captured = []
    real_get = QuerySet.get

    def spy_get(self, *args, **kwargs):
        if self.model is Stage and self.query.select_for_update:
            captured.append(self.query.select_for_update_of)
        return real_get(self, *args, **kwargs)

    for stage_type in TYPES:
        captured.clear()
        for user in (
            (UserFactory(), None) if stage_type == STAGE_TYPE_ROUND_ROBIN else (UserFactory(),)
        ):
            stage, _ = make_soccer_stage(stage_type, entries=4)
            with mock.patch.object(QuerySet, "get", spy_get):
                result = generate_fixtures(stage, actor=user)
            created = [*_created_matches(result)]
            if isinstance(result, StageRound):
                created.append(result)
            for obj in created:
                entry = LogEntry.objects.get_for_object(obj).get(action=LogEntry.Action.CREATE)
                assert entry.actor_id == (user.pk if user else None), stage_type
        assert captured and all(of == expected[stage_type] for of in captured), captured

        # Swiss generates round by round, so "already has matches" is not a refusal there.
        if stage_type != STAGE_TYPE_SWISS:
            count = Match.objects.filter(stage=stage).count()
            with pytest.raises(FixtureGenerationError, match="already has"):
                generate_fixtures(stage)
            assert Match.objects.filter(stage=stage).count() == count
