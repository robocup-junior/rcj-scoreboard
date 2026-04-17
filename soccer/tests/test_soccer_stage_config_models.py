"""Tests for soccer.SoccerStageConfig model and ``max_rounds_for`` helper."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError

from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TournamentFactory,
)
from soccer.models import SoccerStageConfig, max_rounds_for
from soccer.tests.factories import SoccerStageConfigFactory

# ---------------------------------------------------------------------------
# max_rounds_for — the N vs rounds feasibility helper (spec §7.2)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("n", "expected"),
    [
        (2, 1),  # even: N-1
        (3, 3),  # odd: N
        (4, 3),  # even: N-1
        (5, 5),  # odd: N
        (28, 27),  # RCJ Soccer Sim example from the spec
    ],
)
def test_max_rounds_for(n, expected):
    assert max_rounds_for(n) == expected


# ---------------------------------------------------------------------------
# Factory baseline + defaults per stage_type
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_factory_round_robin_defaults():
    cfg = SoccerStageConfigFactory()
    assert cfg.pk is not None
    assert cfg.stage.stage_type == "round_robin"
    assert cfg.rr_legs == 1
    assert cfg.swiss_rounds is None
    assert cfg.se_bracket_size is None


@pytest.mark.django_db
def test_factory_swiss_defaults():
    cfg = SoccerStageConfigFactory(stage=StageFactory(stage_type="swiss"))
    assert cfg.rr_legs is None
    assert cfg.swiss_rounds == 3
    assert cfg.se_bracket_size is None


@pytest.mark.django_db
def test_factory_single_elim_defaults():
    cfg = SoccerStageConfigFactory(stage=StageFactory(stage_type="single_elim"))
    assert cfg.rr_legs is None
    assert cfg.swiss_rounds is None
    assert cfg.se_bracket_size == 4


# ---------------------------------------------------------------------------
# clean() — exactly-one-of-three, keyed off stage.stage_type
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_clean_rr_valid():
    stage = StageFactory(stage_type="round_robin")
    cfg = SoccerStageConfig(stage=stage, rr_legs=2)
    cfg.full_clean()  # must not raise


@pytest.mark.django_db
def test_clean_swiss_valid():
    stage = StageFactory(stage_type="swiss")
    for _ in range(4):
        StageEntryFactory(stage=stage)
    cfg = SoccerStageConfig(stage=stage, swiss_rounds=3)
    cfg.full_clean()


@pytest.mark.django_db
def test_clean_single_elim_valid():
    stage = StageFactory(stage_type="single_elim")
    cfg = SoccerStageConfig(stage=stage, se_bracket_size=8)
    cfg.full_clean()


@pytest.mark.django_db
def test_clean_rr_missing_rr_legs_errors():
    stage = StageFactory(stage_type="round_robin")
    cfg = SoccerStageConfig(stage=stage)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    assert "rr_legs" in exc.value.message_dict


@pytest.mark.django_db
def test_clean_rr_with_swiss_rounds_also_set_errors():
    stage = StageFactory(stage_type="round_robin")
    cfg = SoccerStageConfig(stage=stage, rr_legs=1, swiss_rounds=3)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    assert "swiss_rounds" in exc.value.message_dict


@pytest.mark.django_db
def test_clean_swiss_with_se_bracket_size_errors():
    stage = StageFactory(stage_type="swiss")
    cfg = SoccerStageConfig(stage=stage, swiss_rounds=3, se_bracket_size=4)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    assert "se_bracket_size" in exc.value.message_dict


@pytest.mark.django_db
def test_clean_single_elim_wrong_field_errors():
    stage = StageFactory(stage_type="single_elim")
    cfg = SoccerStageConfig(stage=stage, rr_legs=1)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    # rr_legs is wrong for SE, se_bracket_size is missing.
    assert "rr_legs" in exc.value.message_dict
    assert "se_bracket_size" in exc.value.message_dict


@pytest.mark.django_db
def test_clean_unknown_stage_type_errors():
    stage = StageFactory(stage_type="heats")  # non-soccer type
    cfg = SoccerStageConfig(stage=stage, rr_legs=1)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    assert "__all__" in exc.value.message_dict


# ---------------------------------------------------------------------------
# clean() — per-field ranges
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_clean_rr_legs_must_be_one_or_two():
    stage = StageFactory(stage_type="round_robin")
    cfg = SoccerStageConfig(stage=stage, rr_legs=3)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    assert "rr_legs" in exc.value.message_dict


@pytest.mark.parametrize("bad_size", [0, 1, 3, 5, 6, 7, 9, 10, 12])
@pytest.mark.django_db
def test_clean_se_bracket_size_rejects_non_power_of_two(bad_size):
    stage = StageFactory(stage_type="single_elim")
    cfg = SoccerStageConfig(stage=stage, se_bracket_size=bad_size)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    assert "se_bracket_size" in exc.value.message_dict


@pytest.mark.parametrize("good_size", [2, 4, 8, 16, 32, 64])
@pytest.mark.django_db
def test_clean_se_bracket_size_accepts_power_of_two(good_size):
    stage = StageFactory(stage_type="single_elim")
    cfg = SoccerStageConfig(stage=stage, se_bracket_size=good_size)
    cfg.full_clean()


# ---------------------------------------------------------------------------
# clean() — Swiss feasibility (R <= max_rounds_for(N))
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_clean_swiss_feasibility_ok_even_n():
    stage = StageFactory(stage_type="swiss")
    for _ in range(4):
        StageEntryFactory(stage=stage)
    # max_rounds_for(4) = 3
    cfg = SoccerStageConfig(stage=stage, swiss_rounds=3)
    cfg.full_clean()


@pytest.mark.django_db
def test_clean_swiss_feasibility_rejects_excess_even_n():
    stage = StageFactory(stage_type="swiss")
    for _ in range(4):
        StageEntryFactory(stage=stage)
    cfg = SoccerStageConfig(stage=stage, swiss_rounds=4)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    assert "swiss_rounds" in exc.value.message_dict


@pytest.mark.django_db
def test_clean_swiss_feasibility_ok_odd_n():
    stage = StageFactory(stage_type="swiss")
    for _ in range(5):
        StageEntryFactory(stage=stage)
    # max_rounds_for(5) = 5
    cfg = SoccerStageConfig(stage=stage, swiss_rounds=5)
    cfg.full_clean()


@pytest.mark.django_db
def test_clean_swiss_feasibility_rejects_excess_odd_n():
    stage = StageFactory(stage_type="swiss")
    for _ in range(5):
        StageEntryFactory(stage=stage)
    cfg = SoccerStageConfig(stage=stage, swiss_rounds=6)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    assert "swiss_rounds" in exc.value.message_dict


@pytest.mark.django_db
def test_clean_swiss_feasibility_ignores_withdrawn_entries():
    """Only ``status=active`` entries count toward N."""
    stage = StageFactory(stage_type="swiss")
    for _ in range(4):
        StageEntryFactory(stage=stage)  # status=active by default
    StageEntryFactory(stage=stage, status="withdrawn")
    # Feasibility is computed against N=4, not 5 → max = 3, not 5.
    cfg = SoccerStageConfig(stage=stage, swiss_rounds=4)
    with pytest.raises(ValidationError):
        cfg.full_clean()


@pytest.mark.django_db
def test_clean_swiss_rejected_when_stage_has_fewer_than_two_entries():
    """Spec §7.2 requires N>=2. Saved Swiss stages with 0 or 1 active
    entries are rejected at config save; unsaved stages (no pk) skip
    the count-based check and the fixture generator catches it."""
    stage = StageFactory(stage_type="swiss")
    cfg = SoccerStageConfig(stage=stage, swiss_rounds=3)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    assert "swiss_rounds" in exc.value.message_dict


@pytest.mark.django_db
def test_clean_swiss_rounds_must_be_positive():
    stage = StageFactory(stage_type="swiss")
    cfg = SoccerStageConfig(stage=stage, swiss_rounds=0)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    assert "swiss_rounds" in exc.value.message_dict


# ---------------------------------------------------------------------------
# OneToOne with core.Stage
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_one_config_per_stage():
    stage = StageFactory(stage_type="round_robin")
    SoccerStageConfigFactory(stage=stage)
    with pytest.raises(IntegrityError):
        SoccerStageConfigFactory(stage=stage)


@pytest.mark.django_db
def test_reverse_accessor_soccer_config():
    cfg = SoccerStageConfigFactory()
    assert cfg.stage.soccer_config == cfg


@pytest.mark.django_db
def test_stage_delete_cascades_to_config():
    cfg = SoccerStageConfigFactory()
    stage_pk = cfg.stage.pk
    cfg_pk = cfg.pk
    cfg.stage.delete()
    assert not SoccerStageConfig.objects.filter(pk=cfg_pk).exists()
    from core.models import Stage

    assert not Stage.objects.filter(pk=stage_pk).exists()


# ---------------------------------------------------------------------------
# seed_source_stage — PROTECTs against deletion of the upstream stage
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_seed_source_stage_restrict_blocks_standalone_delete():
    """Deleting only the source stage is rejected because the config
    still references it (RESTRICT). The config is unaffected."""
    from django.db.models.deletion import RestrictedError

    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament)
    source = StageFactory(league=league, stage_type="round_robin")
    target = StageFactory(league=league, stage_type="single_elim")
    cfg = SoccerStageConfigFactory(stage=target, seed_source_stage=source)
    with pytest.raises(RestrictedError):
        source.delete()
    cfg.refresh_from_db()
    assert cfg.seed_source_stage_id == source.pk


# ---------------------------------------------------------------------------
# DB CheckConstraints — safety net when clean() is bypassed
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_db_rejects_zero_type_fields_set():
    """CheckConstraint ``exactly_one_type_field`` rejects rows where
    none of rr_legs/swiss_rounds/se_bracket_size is set."""
    stage = StageFactory(stage_type="round_robin")
    with pytest.raises(IntegrityError):
        SoccerStageConfig.objects.create(stage=stage)


@pytest.mark.django_db
def test_db_rejects_two_type_fields_set():
    stage = StageFactory(stage_type="round_robin")
    with pytest.raises(IntegrityError):
        SoccerStageConfig.objects.create(stage=stage, rr_legs=1, swiss_rounds=3)


@pytest.mark.django_db
def test_db_rejects_rr_legs_out_of_range():
    """CheckConstraint ``rr_legs_valid`` rejects rr_legs values outside {1,2}."""
    stage = StageFactory(stage_type="round_robin")
    cfg = SoccerStageConfigFactory(stage=stage)
    with pytest.raises(IntegrityError):
        SoccerStageConfig.objects.filter(pk=cfg.pk).update(rr_legs=3)


# ---------------------------------------------------------------------------
# __str__
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_str_contains_stage():
    cfg = SoccerStageConfigFactory()
    assert str(cfg.stage) in str(cfg)
