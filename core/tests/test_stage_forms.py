"""Tests for StageForm."""

import pytest

from core.forms import StageForm
from core.tests.factories import LeagueFactory, StageFactory
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    SoccerStageConfig,
)

pytestmark = pytest.mark.django_db


def test_form_fields_are_name_type_and_per_type_config():
    """The form carries ``name`` + ``stage_type`` plus the three
    type-specific soccer-config fields, so a host can set the value
    fixture generation needs without dropping into the admin."""
    form = StageForm()
    assert list(form.fields.keys()) == [
        "name",
        "stage_type",
        "rr_legs",
        "swiss_rounds",
        "se_bracket_size",
    ]


def test_form_does_not_expose_league_app():
    """league_app is assigned by the view (hardcoded to 'soccer'), not
    by the form; host cannot pick the league app from the UI."""
    form = StageForm()
    assert "league_app" not in form.fields


def test_form_does_not_expose_order():
    """order is assigned by the view as max(existing)+1, not user input."""
    form = StageForm()
    assert "order" not in form.fields


def test_form_does_not_expose_status():
    """status transitions are driven by fixture generation and match
    entry, never by the host directly."""
    form = StageForm()
    assert "status" not in form.fields


def test_form_stage_type_choices_are_the_three_soccer_values():
    form = StageForm()
    choice_values = [c[0] for c in form.fields["stage_type"].choices]
    assert set(choice_values) == {
        STAGE_TYPE_ROUND_ROBIN,
        STAGE_TYPE_SWISS,
        STAGE_TYPE_SINGLE_ELIM,
    }


def test_form_rejects_unknown_stage_type():
    form = StageForm(data={"name": "X", "stage_type": "drivetrain"})
    assert not form.is_valid()
    assert "stage_type" in form.errors


def test_form_accepts_each_soccer_type_with_its_config_value():
    data_by_type = {
        STAGE_TYPE_ROUND_ROBIN: {"rr_legs": 1},
        STAGE_TYPE_SWISS: {"swiss_rounds": 4},
        STAGE_TYPE_SINGLE_ELIM: {"se_bracket_size": 8},
    }
    for stype, extra in data_by_type.items():
        form = StageForm(data={"name": "X", "stage_type": stype, **extra})
        assert form.is_valid(), (stype, form.errors)


# ---------------------------------------------------------------------------
# Per-type config field: required-for-its-type validation
# ---------------------------------------------------------------------------


def test_round_robin_requires_rr_legs():
    form = StageForm(data={"name": "X", "stage_type": STAGE_TYPE_ROUND_ROBIN})
    assert not form.is_valid()
    assert "rr_legs" in form.errors


def test_swiss_requires_swiss_rounds():
    form = StageForm(data={"name": "X", "stage_type": STAGE_TYPE_SWISS})
    assert not form.is_valid()
    assert "swiss_rounds" in form.errors


def test_single_elim_requires_se_bracket_size():
    form = StageForm(data={"name": "X", "stage_type": STAGE_TYPE_SINGLE_ELIM})
    assert not form.is_valid()
    assert "se_bracket_size" in form.errors


def test_single_elim_rejects_non_power_of_two_bracket():
    form = StageForm(data={"name": "X", "stage_type": STAGE_TYPE_SINGLE_ELIM, "se_bracket_size": 6})
    assert not form.is_valid()
    assert "se_bracket_size" in form.errors


def test_round_robin_rejects_out_of_range_legs():
    form = StageForm(data={"name": "X", "stage_type": STAGE_TYPE_ROUND_ROBIN, "rr_legs": 3})
    assert not form.is_valid()
    assert "rr_legs" in form.errors


def test_config_field_for_other_types_is_ignored():
    """Only the field matching ``stage_type`` is required; a stray value
    in another type's field neither blocks validation nor leaks into the
    saved config."""
    form = StageForm(
        data={
            "name": "X",
            "stage_type": STAGE_TYPE_ROUND_ROBIN,
            "rr_legs": 1,
            "swiss_rounds": 99,  # irrelevant for a round-robin stage
        }
    )
    assert form.is_valid(), form.errors


def test_invalid_value_in_non_selected_config_field_does_not_block():
    """A stale, individually-invalid value in a config field that does not
    match the selected stage type must not fail validation — Django cleans
    each field before ``clean()`` runs, so a value left behind in a
    JS-hidden input (e.g. swiss_rounds=0 after switching to round-robin)
    would otherwise raise an error on a field the user can no longer see.
    """
    form = StageForm(
        data={
            "name": "X",
            "stage_type": STAGE_TYPE_ROUND_ROBIN,
            "rr_legs": 1,
            "swiss_rounds": 0,  # below min_value=1, but irrelevant for RR
        }
    )
    assert form.is_valid(), form.errors


# ---------------------------------------------------------------------------
# apply_config(): writes the one-to-one SoccerStageConfig
# ---------------------------------------------------------------------------


def _valid_form(stage, stype, extra):
    form = StageForm(
        data={"name": stage.name, "stage_type": stype, **extra},
        instance=stage,
    )
    assert form.is_valid(), form.errors
    return form


def test_apply_config_creates_config_with_matching_field():
    league = LeagueFactory(abbrev="IR")
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
    form = _valid_form(stage, STAGE_TYPE_ROUND_ROBIN, {"rr_legs": 2})
    form.save()
    form.apply_config(stage)
    config = SoccerStageConfig.objects.get(stage=stage)
    assert config.rr_legs == 2
    assert config.swiss_rounds is None
    assert config.se_bracket_size is None


def test_apply_config_on_type_change_swaps_the_field():
    """Editing a round-robin stage into a Swiss stage must null the
    old ``rr_legs`` and set ``swiss_rounds`` so the 'exactly one set'
    DB constraint still holds."""
    league = LeagueFactory(abbrev="IR")
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
    SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

    stage.stage_type = STAGE_TYPE_SWISS
    stage.save()
    form = _valid_form(stage, STAGE_TYPE_SWISS, {"swiss_rounds": 5})
    form.save()
    form.apply_config(stage)

    config = SoccerStageConfig.objects.get(stage=stage)
    assert config.rr_legs is None
    assert config.swiss_rounds == 5
    assert config.se_bracket_size is None


def test_apply_config_preserves_seed_fields_on_edit():
    """Re-saving the type-specific value must not clobber the
    seeding fields that live on the same config row."""
    league = LeagueFactory(abbrev="IR")
    source = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_ROUND_ROBIN)
    stage = StageFactory(league=league, order=2, stage_type=STAGE_TYPE_SINGLE_ELIM)
    SoccerStageConfig.objects.create(
        stage=stage,
        se_bracket_size=4,
        seed_source_stage=source,
        num_qualifiers=4,
    )
    form = _valid_form(stage, STAGE_TYPE_SINGLE_ELIM, {"se_bracket_size": 8})
    form.save()
    form.apply_config(stage)

    config = SoccerStageConfig.objects.get(stage=stage)
    assert config.se_bracket_size == 8
    assert config.seed_source_stage_id == source.pk
    assert config.num_qualifiers == 4


def test_swiss_rounds_over_max_for_existing_entries_is_rejected():
    """Editing a Swiss stage that already has entries must reject a round
    count above ``max_rounds_for(active entries)`` — otherwise the
    next-round UI shows the infeasible round as OK and generation only
    fails late when rematch-free pairings are exhausted. Mirrors the
    ``SoccerStageConfig.clean()`` guard that ``apply_config()`` bypasses.
    """
    from core.tests.factories import StageEntryFactory

    league = LeagueFactory(abbrev="IR")
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
    for _ in range(4):
        StageEntryFactory(stage=stage)  # max_rounds_for(4) == 3
    form = StageForm(
        data={"name": stage.name, "stage_type": STAGE_TYPE_SWISS, "swiss_rounds": 4},
        instance=stage,
    )
    assert not form.is_valid()
    assert "swiss_rounds" in form.errors


def test_swiss_rounds_within_max_for_existing_entries_is_accepted():
    from core.tests.factories import StageEntryFactory

    league = LeagueFactory(abbrev="IR")
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
    for _ in range(4):
        StageEntryFactory(stage=stage)
    form = StageForm(
        data={"name": stage.name, "stage_type": STAGE_TYPE_SWISS, "swiss_rounds": 3},
        instance=stage,
    )
    assert form.is_valid(), form.errors


def test_swiss_rounds_not_capped_before_entries_exist():
    """At create time (or before entries are added) there is nothing to
    validate against; a generous round count stays valid and the fixture
    generator remains the authoritative gate."""
    form = StageForm(data={"name": "Swiss", "stage_type": STAGE_TYPE_SWISS, "swiss_rounds": 99})
    assert form.is_valid(), form.errors


def test_edit_form_prefills_existing_config_value():
    league = LeagueFactory(abbrev="IR")
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
    SoccerStageConfig.objects.create(stage=stage, se_bracket_size=16)
    form = StageForm(instance=stage)
    assert form.fields["se_bracket_size"].initial == 16 or form.initial.get("se_bracket_size") == 16
