"""Tests for soccer.SoccerStageConfig model and ``max_rounds_for`` helper."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db.models.deletion import RestrictedError

from core.models import Stage, StageEntry
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TournamentFactory,
)
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    SoccerStageConfig,
    max_rounds_for,
)
from soccer.tests.factories import SoccerStageConfigFactory

# ---------------------------------------------------------------------------
# max_rounds_for — the N vs rounds feasibility helper (spec §7.2)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("n", "expected"),
    [
        (2, 1),  # even: N-1 — minimum valid Swiss stage
        (3, 3),  # odd: N
        (4, 3),
        (5, 5),
        (6, 5),  # even: guards against "N-1 if odd else N" bug
        (7, 7),  # odd: guards against the same bug, mirrored
        (28, 27),  # RCJ Soccer Sim: 28 teams, formula caps at 27
    ],
)
def test_max_rounds_for_valid_domain(n, expected):
    assert max_rounds_for(n) == expected


@pytest.mark.parametrize("n", [-1, 0, 1])
def test_max_rounds_for_raises_below_domain(n):
    """Spec §7.2 requires N>=2; helper must not silently return a
    bogus value outside its domain."""
    with pytest.raises(ValueError):
        max_rounds_for(n)


# ---------------------------------------------------------------------------
# Factory baseline — one valid config per stage_type
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("stage_type", "set_field"),
    [
        (STAGE_TYPE_ROUND_ROBIN, "rr_legs"),
        (STAGE_TYPE_SWISS, "swiss_rounds"),
        (STAGE_TYPE_SINGLE_ELIM, "se_bracket_size"),
    ],
)
@pytest.mark.django_db
def test_factory_produces_valid_config(stage_type, set_field):
    """The factory's lazy_attribute dispatches on stage_type; the
    resulting row must satisfy every DB CheckConstraint (we created
    it via .objects, which hits the DB) and clean() where applicable."""
    cfg = SoccerStageConfigFactory(stage=StageFactory(stage_type=stage_type))
    assert getattr(cfg, set_field) is not None
    # Swiss's clean() needs N>=2 active entries — covered elsewhere, skip.
    if stage_type != STAGE_TYPE_SWISS:
        cfg.full_clean()


# ---------------------------------------------------------------------------
# clean() — exactly-one-of-three, keyed off stage.stage_type
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("stage_type", "field", "value"),
    [
        (STAGE_TYPE_ROUND_ROBIN, "rr_legs", 1),
        (STAGE_TYPE_ROUND_ROBIN, "rr_legs", 2),
        (STAGE_TYPE_SINGLE_ELIM, "se_bracket_size", 2),
        (STAGE_TYPE_SINGLE_ELIM, "se_bracket_size", 8),
    ],
)
@pytest.mark.django_db
def test_clean_accepts_matched_type_field(stage_type, field, value):
    stage = StageFactory(stage_type=stage_type)
    cfg = SoccerStageConfig(stage=stage, **{field: value})
    cfg.full_clean()


@pytest.mark.django_db
def test_clean_swiss_matched_type_field():
    """Swiss needs entries for full_clean() to pass; isolated from the
    parametrized happy-path test above."""
    stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
    for _ in range(4):
        StageEntryFactory(stage=stage)
    cfg = SoccerStageConfig(stage=stage, swiss_rounds=3)
    cfg.full_clean()


@pytest.mark.django_db
def test_clean_rr_missing_rr_legs_errors():
    stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
    cfg = SoccerStageConfig(stage=stage)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    assert "rr_legs" in exc.value.message_dict


@pytest.mark.django_db
def test_clean_rr_with_swiss_rounds_also_set_errors():
    stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
    cfg = SoccerStageConfig(stage=stage, rr_legs=1, swiss_rounds=3)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    assert "swiss_rounds" in exc.value.message_dict


@pytest.mark.django_db
def test_clean_swiss_with_se_bracket_size_errors():
    stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
    cfg = SoccerStageConfig(stage=stage, swiss_rounds=3, se_bracket_size=4)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    assert "se_bracket_size" in exc.value.message_dict


@pytest.mark.django_db
def test_clean_single_elim_wrong_field_errors():
    stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
    cfg = SoccerStageConfig(stage=stage, rr_legs=1)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    assert "rr_legs" in exc.value.message_dict
    assert "se_bracket_size" in exc.value.message_dict


@pytest.mark.django_db
def test_clean_unknown_stage_type_errors():
    stage = StageFactory(stage_type="drivetrain")  # non-soccer type
    cfg = SoccerStageConfig(stage=stage, rr_legs=1)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    assert "__all__" in exc.value.message_dict


@pytest.mark.django_db
def test_clean_non_soccer_league_app_rejected():
    """A stage whose league_app isn't "soccer" cannot host a soccer
    config — even if its stage_type happens to spell a soccer value
    (future rescue app might reuse 'round_robin' for its own bracket)."""
    stage = StageFactory(league_app="rescue", stage_type=STAGE_TYPE_ROUND_ROBIN)
    cfg = SoccerStageConfig(stage=stage, rr_legs=1)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    assert "__all__" in exc.value.message_dict
    assert "league_app" in exc.value.message_dict["__all__"][0]


# ---------------------------------------------------------------------------
# clean() — per-field ranges
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_clean_rr_legs_must_be_one_or_two():
    """IntegerChoices-driven full_clean() catches out-of-range rr_legs."""
    stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
    cfg = SoccerStageConfig(stage=stage, rr_legs=3)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    assert "rr_legs" in exc.value.message_dict


@pytest.mark.parametrize("bad_size", [0, 1, 3, 5, 6, 7, 9, 10, 12])
@pytest.mark.django_db
def test_clean_se_bracket_size_rejects_non_power_of_two(bad_size):
    stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
    cfg = SoccerStageConfig(stage=stage, se_bracket_size=bad_size)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    assert "se_bracket_size" in exc.value.message_dict


@pytest.mark.parametrize("good_size", [2, 4, 8, 16, 32, 64])
@pytest.mark.django_db
def test_clean_se_bracket_size_accepts_power_of_two(good_size):
    stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
    cfg = SoccerStageConfig(stage=stage, se_bracket_size=good_size)
    cfg.full_clean()


@pytest.mark.django_db
def test_clean_swiss_rounds_must_be_positive():
    stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
    cfg = SoccerStageConfig(stage=stage, swiss_rounds=0)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    assert "swiss_rounds" in exc.value.message_dict


# ---------------------------------------------------------------------------
# clean() — Swiss feasibility (R <= max_rounds_for(N))
# ---------------------------------------------------------------------------


def _swiss_stage_with_entries(n):
    stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
    for _ in range(n):
        StageEntryFactory(stage=stage)
    return stage


@pytest.mark.parametrize(
    ("n", "rounds"),
    [
        (2, 1),  # boundary — max_rounds_for(2)=1
        (4, 3),  # even: N-1
        (5, 5),  # odd: N
    ],
)
@pytest.mark.django_db
def test_clean_swiss_feasibility_boundary_ok(n, rounds):
    stage = _swiss_stage_with_entries(n)
    SoccerStageConfig(stage=stage, swiss_rounds=rounds).full_clean()


@pytest.mark.parametrize(
    ("n", "rounds"),
    [
        (2, 2),  # boundary+1 — first over-limit for minimum N
        (4, 4),
        (5, 6),
    ],
)
@pytest.mark.django_db
def test_clean_swiss_feasibility_over_limit_rejected(n, rounds):
    stage = _swiss_stage_with_entries(n)
    cfg = SoccerStageConfig(stage=stage, swiss_rounds=rounds)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    assert "swiss_rounds" in exc.value.message_dict


@pytest.mark.django_db
def test_clean_swiss_feasibility_ignores_withdrawn_entries():
    """Only ``status=active`` entries count toward N (spec §7.2)."""
    stage = _swiss_stage_with_entries(4)
    StageEntryFactory(stage=stage, status=StageEntry.Status.WITHDRAWN)
    # N=4 (withdrawn excluded) → max=3, so swiss_rounds=4 must be rejected
    with pytest.raises(ValidationError):
        SoccerStageConfig(stage=stage, swiss_rounds=4).full_clean()


@pytest.mark.parametrize("n_entries", [0, 1])
@pytest.mark.django_db
def test_clean_swiss_rejected_when_stage_has_fewer_than_two_entries(n_entries):
    """Spec §7.2 requires N>=2. Saved Swiss stages with 0 or 1 active
    entries are rejected at config save."""
    stage = _swiss_stage_with_entries(n_entries)
    cfg = SoccerStageConfig(stage=stage, swiss_rounds=3)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    assert "swiss_rounds" in exc.value.message_dict


# ---------------------------------------------------------------------------
# clean() — seed_source_stage invariants
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_clean_seed_source_stage_rejects_self_reference():
    stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
    cfg = SoccerStageConfig(stage=stage, se_bracket_size=4, seed_source_stage=stage)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    assert "seed_source_stage" in exc.value.message_dict


@pytest.mark.django_db
def test_clean_seed_source_stage_rejects_cross_tournament():
    t1 = TournamentFactory()
    t2 = TournamentFactory()
    source = StageFactory(league=LeagueFactory(tournament=t1), stage_type=STAGE_TYPE_ROUND_ROBIN)
    target = StageFactory(league=LeagueFactory(tournament=t2), stage_type=STAGE_TYPE_SINGLE_ELIM)
    cfg = SoccerStageConfig(stage=target, se_bracket_size=4, seed_source_stage=source)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    assert "seed_source_stage" in exc.value.message_dict


@pytest.mark.django_db
def test_clean_seed_source_stage_rejects_cross_league_same_tournament():
    """Cross-league seed sources in the same tournament are rejected:
    Round 2 tightened Round 1's tournament-scope invariant to a
    same-league invariant to match the typical RCJ workflow."""
    tournament = TournamentFactory()
    source = StageFactory(
        league=LeagueFactory(tournament=tournament), stage_type=STAGE_TYPE_ROUND_ROBIN
    )
    target = StageFactory(
        league=LeagueFactory(tournament=tournament), stage_type=STAGE_TYPE_SINGLE_ELIM
    )
    cfg = SoccerStageConfig(stage=target, se_bracket_size=4, seed_source_stage=source)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    assert "seed_source_stage" in exc.value.message_dict
    assert "same league" in exc.value.message_dict["seed_source_stage"][0]


@pytest.mark.django_db
def test_clean_seed_source_stage_rejects_later_stage_as_source():
    """seed_source_stage must come before the config's stage in the
    league order — forbids forward-seed and same-order loops."""
    league = LeagueFactory()
    earlier = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
    later = StageFactory(league=league, order=5, stage_type=STAGE_TYPE_ROUND_ROBIN)
    cfg = SoccerStageConfig(stage=earlier, se_bracket_size=4, seed_source_stage=later)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    assert "seed_source_stage" in exc.value.message_dict


@pytest.mark.django_db
def test_clean_seed_source_stage_rejects_non_soccer_source():
    league = LeagueFactory()
    source = StageFactory(league=league, league_app="rescue", stage_type=STAGE_TYPE_ROUND_ROBIN)
    target = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
    cfg = SoccerStageConfig(stage=target, se_bracket_size=4, seed_source_stage=source)
    with pytest.raises(ValidationError) as exc:
        cfg.full_clean()
    assert "seed_source_stage" in exc.value.message_dict


@pytest.mark.django_db
def test_clean_seed_source_stage_accepts_earlier_stage_same_league():
    """Happy path: source and target in the same league, source's
    order strictly less than target's — the typical RR → SE flow."""
    league = LeagueFactory()
    source = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_ROUND_ROBIN)
    target = StageFactory(league=league, order=2, stage_type=STAGE_TYPE_SINGLE_ELIM)
    cfg = SoccerStageConfig(stage=target, se_bracket_size=4, seed_source_stage=source)
    cfg.full_clean()


# ---------------------------------------------------------------------------
# OneToOne with core.Stage + reverse accessors
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_one_config_per_stage():
    stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
    SoccerStageConfigFactory(stage=stage)
    with pytest.raises(IntegrityError):
        SoccerStageConfigFactory(stage=stage)


@pytest.mark.django_db
def test_reverse_accessor_soccer_config():
    cfg = SoccerStageConfigFactory()
    assert cfg.stage.soccer_config == cfg


@pytest.mark.django_db
def test_reverse_accessor_seeds_for():
    league = LeagueFactory()
    source = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_ROUND_ROBIN)
    target = StageFactory(league=league, order=2, stage_type=STAGE_TYPE_SINGLE_ELIM)
    cfg = SoccerStageConfigFactory(stage=target, seed_source_stage=source)
    assert list(source.seeds_for.all()) == [cfg]


@pytest.mark.django_db
def test_stage_delete_cascades_to_config():
    cfg = SoccerStageConfigFactory()
    stage_pk = cfg.stage.pk
    cfg_pk = cfg.pk
    cfg.stage.delete()
    assert not SoccerStageConfig.objects.filter(pk=cfg_pk).exists()
    assert not Stage.objects.filter(pk=stage_pk).exists()


# ---------------------------------------------------------------------------
# seed_source_stage on_delete=RESTRICT semantics
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_seed_source_stage_restrict_blocks_standalone_delete():
    """Deleting only the source stage is rejected because the config
    still references it (RESTRICT). The config survives intact."""
    league = LeagueFactory()
    source = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_ROUND_ROBIN)
    target = StageFactory(league=league, order=2, stage_type=STAGE_TYPE_SINGLE_ELIM)
    cfg = SoccerStageConfigFactory(stage=target, seed_source_stage=source)
    with pytest.raises(RestrictedError):
        source.delete()
    cfg.refresh_from_db()
    assert cfg.seed_source_stage_id == source.pk


@pytest.mark.django_db
def test_tournament_wide_delete_succeeds_even_with_cross_stage_seed_link():
    """The reason to use RESTRICT over PROTECT: deleting a whole
    tournament cascades through leagues → stages → configs. Even
    though the config references a sibling stage, RESTRICT allows the
    operation because the source stage is swept in the same cascade.
    PROTECT would block the tournament delete entirely.

    Assert every row is gone — if the FK were quietly switched to
    CASCADE / SET_NULL, the stage-row assertion alone would still pass
    but the config would survive (a latent correctness regression)."""
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament)
    source = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_ROUND_ROBIN)
    target = StageFactory(league=league, order=2, stage_type=STAGE_TYPE_SINGLE_ELIM)
    cfg = SoccerStageConfigFactory(stage=target, seed_source_stage=source)
    cfg_pk = cfg.pk
    tournament.delete()  # must not raise
    assert not Stage.objects.filter(pk__in=[source.pk, target.pk]).exists()
    assert not SoccerStageConfig.objects.filter(pk=cfg_pk).exists()


# ---------------------------------------------------------------------------
# DB CheckConstraints — safety net when clean() is bypassed
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_db_rejects_zero_type_fields_set():
    stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
    with pytest.raises(IntegrityError):
        SoccerStageConfig.objects.create(stage=stage)


@pytest.mark.parametrize(
    "combo",
    [
        {"rr_legs": 1, "swiss_rounds": 3},
        {"rr_legs": 1, "se_bracket_size": 4},
        {"swiss_rounds": 3, "se_bracket_size": 4},
        {"rr_legs": 1, "swiss_rounds": 3, "se_bracket_size": 4},
    ],
)
@pytest.mark.django_db
def test_db_rejects_multiple_type_fields_set(combo):
    stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
    with pytest.raises(IntegrityError):
        SoccerStageConfig.objects.create(stage=stage, **combo)


@pytest.mark.django_db
def test_db_rejects_rr_legs_out_of_range():
    stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
    cfg = SoccerStageConfigFactory(stage=stage)
    with pytest.raises(IntegrityError):
        SoccerStageConfig.objects.filter(pk=cfg.pk).update(rr_legs=3)


@pytest.mark.django_db
def test_db_rejects_swiss_rounds_zero():
    stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
    with pytest.raises(IntegrityError):
        SoccerStageConfig.objects.create(stage=stage, swiss_rounds=0)


@pytest.mark.parametrize("bad_size", [1, 3, 5, 7, 100, 255, 512])
@pytest.mark.django_db
def test_db_rejects_se_bracket_size_not_in_supported_set(bad_size):
    """The DB CheckConstraint ``se_bracket_size_power_of_two`` rejects
    any value outside the bounded set SUPPORTED_SE_BRACKET_SIZES even
    via raw .objects.create() that bypasses clean()."""
    stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
    with pytest.raises(IntegrityError):
        SoccerStageConfig.objects.create(stage=stage, se_bracket_size=bad_size)


@pytest.mark.django_db
def test_db_rejects_num_qualifiers_zero():
    stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
    with pytest.raises(IntegrityError):
        SoccerStageConfig.objects.create(stage=stage, rr_legs=1, num_qualifiers=0)


# ---------------------------------------------------------------------------
# stage immutability via save()
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_save_rejects_stage_reassignment():
    """Direct ORM .save() on an existing row must refuse to swap the
    OneToOne target stage — admin freezes the widget but that's a UI
    guard only. ``.update()`` deliberately remains an escape hatch."""
    cfg = SoccerStageConfigFactory()
    other_stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
    cfg.stage = other_stage
    with pytest.raises(ValueError):
        cfg.save()


@pytest.mark.django_db
def test_save_accepts_non_stage_field_updates():
    """The immutability check only fires on stage_id changes; other
    fields must remain editable via .save()."""
    cfg = SoccerStageConfigFactory()
    cfg.num_qualifiers = 2
    cfg.save()
    cfg.refresh_from_db()
    assert cfg.num_qualifiers == 2


# ---------------------------------------------------------------------------
# __str__
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_str_exact_format():
    cfg = SoccerStageConfigFactory()
    assert str(cfg) == f"Soccer config: {cfg.stage}"
