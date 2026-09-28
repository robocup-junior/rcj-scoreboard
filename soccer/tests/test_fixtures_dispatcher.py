"""``generate_fixtures`` dispatch plus the guards every generator shares."""

from unittest import mock

import pytest
from auditlog.models import LogEntry
from django.core.exceptions import ValidationError
from django.db.models import QuerySet

import soccer.fixtures
from core.models import Stage, StageEntry, StageRound
from core.tests.factories import StageEntryFactory, StageFactory, UserFactory
from soccer.fixtures import FixtureGenerationError, generate_fixtures
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
    SoccerStageConfig,
)
from soccer.tests.factories import make_soccer_stage

pytestmark = pytest.mark.django_db

# stage_type -> (type-label in the refusal, config field, a different type)
TYPES = {
    STAGE_TYPE_ROUND_ROBIN: ("round-robin", "rr_legs", STAGE_TYPE_SWISS),
    STAGE_TYPE_SWISS: ("Swiss", "swiss_rounds", STAGE_TYPE_ROUND_ROBIN),
    STAGE_TYPE_SINGLE_ELIM: ("single-elim", "se_bracket_size", STAGE_TYPE_ROUND_ROBIN),
}
all_types = pytest.mark.parametrize("stage_type", list(TYPES))
# Swiss generates round by round, so "already has matches" is not a refusal there.
one_shot_types = pytest.mark.parametrize(
    "stage_type", [STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM]
)


def _created_matches(result):
    return list(result.matches.all()) if isinstance(result, StageRound) else result


@pytest.mark.parametrize(
    ("stage_type", "result_type", "match_count"),
    [
        (STAGE_TYPE_ROUND_ROBIN, list, 6),
        (STAGE_TYPE_SINGLE_ELIM, list, 3),
        (STAGE_TYPE_SWISS, StageRound, 2),
    ],
)
def test_dispatches_by_stage_type(stage_type, result_type, match_count):
    stage, _ = make_soccer_stage(stage_type, entries=4)
    stage.league.tournament.has_third_place_match = False
    stage.league.tournament.save()
    result = generate_fixtures(stage)
    assert isinstance(result, result_type)
    assert Match.objects.filter(stage=stage).count() == match_count


def test_rejects_unsupported_stage_type():
    with pytest.raises(FixtureGenerationError, match="unsupported stage_type"):
        generate_fixtures(StageFactory(stage_type="not_a_real_type"))


def test_passes_actor_through_each_branch(monkeypatch):
    names = ("generate_round_robin", "generate_swiss_round", "generate_single_elim")
    captured = {}

    def capture(name):
        def generator(stage, *, actor=None):
            captured[name] = actor

        return generator

    for name in names:
        monkeypatch.setattr(soccer.fixtures, name, capture(name))
    sentinel = object()
    for stage_type in TYPES:
        generate_fixtures(StageFactory(stage_type=stage_type), actor=sentinel)
    assert captured == dict.fromkeys(names, sentinel)


def test_fixture_generation_error_is_a_validation_error():
    assert issubclass(FixtureGenerationError, ValidationError)


@all_types
def test_refuses_stage_of_another_type_checked_on_the_locked_row(stage_type):
    label, _, other = TYPES[stage_type]
    stage, _ = make_soccer_stage(other, entries=4)
    stage.stage_type = stage_type  # stale in-memory value
    with pytest.raises(FixtureGenerationError, match=f"not a {label}"):
        generate_fixtures(stage)
    assert not Match.objects.filter(stage=stage).exists()


@all_types
def test_refuses_missing_config(stage_type):
    with pytest.raises(FixtureGenerationError, match="no SoccerStageConfig"):
        generate_fixtures(StageFactory(stage_type=stage_type))


@all_types
def test_refuses_config_whose_type_field_was_nulled_by_update(stage_type):
    _, field, _ = TYPES[stage_type]
    stage, _ = make_soccer_stage(stage_type, entries=4)
    # Swap to another type field so the exactly-one CheckConstraint still holds.
    other_field = "swiss_rounds" if field != "swiss_rounds" else "rr_legs"
    SoccerStageConfig.objects.filter(stage=stage).update(**{field: None, other_field: 1})
    with pytest.raises(FixtureGenerationError, match=f"no {field}"):
        generate_fixtures(Stage.objects.get(pk=stage.pk))


@pytest.mark.parametrize(
    ("stage_type", "field", "value"),
    [(STAGE_TYPE_ROUND_ROBIN, "rr_legs", 3), (STAGE_TYPE_SINGLE_ELIM, "se_bracket_size", 3)],
)
def test_refuses_unsupported_config_value(stage_type, field, value):
    """The DB CHECK blocks these values, so the config is faked in memory."""
    stage, _ = make_soccer_stage(stage_type, entries=3)
    fake = mock.MagicMock(spec=stage.soccer_config, **{field: value})
    with (
        mock.patch.object(
            Stage, "soccer_config", new_callable=mock.PropertyMock, return_value=fake
        ),
        pytest.raises(FixtureGenerationError, match="not in"),
    ):
        generate_fixtures(stage)


@one_shot_types
def test_refuses_to_regenerate_over_existing_matches(stage_type):
    stage, _ = make_soccer_stage(stage_type, entries=2)
    generate_fixtures(stage)
    count = Match.objects.filter(stage=stage).count()
    with pytest.raises(FixtureGenerationError, match="already has"):
        generate_fixtures(stage)
    assert Match.objects.filter(stage=stage).count() == count


@all_types
def test_stage_lock_names_explicit_targets(stage_type):
    """A bare FOR UPDATE across a nullable outer join 500s on PostgreSQL; SQLite has no
    FOR UPDATE at all, so spy on the lock query's targets instead."""
    stage, _ = make_soccer_stage(stage_type, entries=4)
    captured = []
    real_get = QuerySet.get

    def spy_get(self, *args, **kwargs):
        if self.model is Stage and self.query.select_for_update:
            captured.append(self.query.select_for_update_of)
        return real_get(self, *args, **kwargs)

    with mock.patch.object(QuerySet, "get", spy_get):
        generate_fixtures(stage)
    assert captured
    expected = {
        STAGE_TYPE_ROUND_ROBIN: ("self",),
        STAGE_TYPE_SINGLE_ELIM: ("self", "league", "league__tournament"),
        STAGE_TYPE_SWISS: ("self", "league"),
    }[stage_type]
    assert all(of == expected for of in captured), captured


@all_types
def test_freezes_active_entries_only_and_keeps_existing_stamps(stage_type):
    stage, entries = make_soccer_stage(stage_type, entries=4)
    withdrawn = StageEntryFactory(stage=stage, status=StageEntry.Status.WITHDRAWN)
    entries[0].refresh_from_db()
    pinned = entries[0].entered_at  # frozen_at >= entered_at is a DB CHECK
    StageEntry.objects.filter(pk=entries[0].pk).update(frozen_at=pinned)

    generate_fixtures(stage)

    frozen = dict(stage.entries.values_list("pk", "frozen_at"))
    assert frozen[entries[0].pk] == pinned
    assert all(frozen[e.pk] is not None for e in entries)
    assert frozen[withdrawn.pk] is None


@all_types
@pytest.mark.parametrize("with_actor", [True, False])
def test_create_log_entries_carry_the_actor(stage_type, with_actor):
    stage, _ = make_soccer_stage(stage_type, entries=4)
    user = UserFactory() if with_actor else None
    result = generate_fixtures(stage, actor=user)
    created = [*_created_matches(result)]
    if isinstance(result, StageRound):
        created.append(result)
    for obj in created:
        entry = LogEntry.objects.get_for_object(obj).get(action=LogEntry.Action.CREATE)
        assert entry.actor_id == (user.pk if user else None)
