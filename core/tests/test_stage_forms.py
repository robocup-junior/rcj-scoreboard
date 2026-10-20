"""StageForm: type-specific soccer config fields and their upsert on save."""

import pytest

from core.forms.tournament import StageForm
from core.models import Stage
from core.tests.factories import StageEntryFactory, StageFactory
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    SoccerStageConfig,
)

pytestmark = pytest.mark.django_db

RR, SWISS, SE = STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SWISS, STAGE_TYPE_SINGLE_ELIM


def _form(stage_type, instance=None, **extra):
    name = instance.name if instance else "X"
    return StageForm(data={"name": name, "stage_type": stage_type, **extra}, instance=instance)


def _config_values(stage):
    config = SoccerStageConfig.objects.get(stage=stage)
    return config.rr_legs, config.swiss_rounds, config.se_bracket_size


def test_fields_exclude_view_owned_columns():
    form = StageForm()
    assert list(form.fields) == ["name", "stage_type", "rr_legs", "swiss_rounds", "se_bracket_size"]
    assert {value for value, _ in form.fields["stage_type"].choices} == {RR, SWISS, SE}


@pytest.mark.parametrize(
    ("stage_type", "extra"),
    [
        (RR, {"rr_legs": 1}),
        (SWISS, {"swiss_rounds": 99}),  # no cap before the stage has entries
        (SE, {"se_bracket_size": 8}),
        # Another type's value (even an invalid, JS-hidden one) is ignored.
        (RR, {"rr_legs": 1, "swiss_rounds": 99}),
        (RR, {"rr_legs": 1, "swiss_rounds": 0}),
    ],
)
def test_valid(stage_type, extra):
    form = _form(stage_type, **extra)
    assert form.is_valid(), form.errors


@pytest.mark.parametrize(
    ("stage_type", "extra", "field"),
    [
        ("drivetrain", {}, "stage_type"),
        (RR, {}, "rr_legs"),
        (SWISS, {}, "swiss_rounds"),
        (SE, {}, "se_bracket_size"),
        (SE, {"se_bracket_size": 6}, "se_bracket_size"),
        (RR, {"rr_legs": 3}, "rr_legs"),
        (SWISS, {"swiss_rounds": 2_147_483_648}, "swiss_rounds"),  # past the DB column max
    ],
)
def test_invalid(stage_type, extra, field):
    form = _form(stage_type, **extra)
    assert not form.is_valid()
    assert field in form.errors


def test_invalid_value_is_not_also_reported_as_required():
    form = _form(RR, rr_legs=3)
    assert not form.is_valid()
    assert not any("required for this stage type" in e for e in form.errors["rr_legs"])


@pytest.mark.parametrize(("swiss_rounds", "valid"), [(3, True), (4, False)])
def test_swiss_rounds_capped_by_active_entries(swiss_rounds, valid):
    stage = StageFactory(stage_type=SWISS)
    for _ in range(4):
        StageEntryFactory(stage=stage)  # max_rounds_for(4) == 3
    form = _form(SWISS, instance=stage, swiss_rounds=swiss_rounds)
    assert form.is_valid() is valid
    assert ("swiss_rounds" in form.errors) is not valid


def test_save_writes_config_for_the_chosen_type():
    stage = StageFactory(stage_type=RR)
    form = _form(RR, instance=stage, rr_legs=2)
    assert form.is_valid(), form.errors
    form.save()
    assert _config_values(stage) == (2, None, None)


def test_save_on_type_change_swaps_the_config_field():
    stage = StageFactory(stage_type=RR)
    SoccerStageConfig.objects.create(stage=stage, rr_legs=1)
    form = _form(SWISS, instance=stage, swiss_rounds=5)
    assert form.is_valid(), form.errors
    form.save()
    assert _config_values(stage) == (None, 5, None)


def test_save_updates_a_config_created_concurrently():
    base = StageFactory(stage_type=RR)
    stage = Stage.objects.get(pk=base.pk)
    form = _form(RR, instance=stage, rr_legs=2)
    assert form.is_valid(), form.errors  # the form has now cached soccer_config=None
    SoccerStageConfig.objects.create(stage=Stage.objects.get(pk=base.pk), rr_legs=1)
    form.save()
    assert SoccerStageConfig.objects.filter(stage=base).count() == 1
    assert _config_values(base) == (2, None, None)


def test_save_keeps_seeding_fields():
    source = StageFactory(order=1)
    stage = StageFactory(league=source.league, order=2, stage_type=SE)
    SoccerStageConfig.objects.create(
        stage=stage, se_bracket_size=4, seed_source_stage=source, num_qualifiers=4
    )
    form = _form(SE, instance=stage, se_bracket_size=8)
    assert form.is_valid(), form.errors
    form.save()
    config = SoccerStageConfig.objects.get(stage=stage)
    assert (config.se_bracket_size, config.seed_source_stage, config.num_qualifiers) == (
        8,
        source,
        4,
    )


def test_edit_form_prefills_existing_config_value():
    stage = StageFactory(stage_type=SE)
    SoccerStageConfig.objects.create(stage=stage, se_bracket_size=16)
    assert StageForm(instance=stage).initial["se_bracket_size"] == 16


@pytest.mark.parametrize(
    ("stage_type", "extra", "name"),
    [
        (RR, {"rr_legs": 1}, "Group stage"),
        (SWISS, {"swiss_rounds": 3}, "Swiss"),
        (SE, {"se_bracket_size": 4}, "Knockout"),
    ],
)
def test_blank_name_defaults_from_the_stage_type(stage_type, extra, name):
    form = StageForm(data={"name": "  ", "stage_type": stage_type, **extra})
    assert form.is_valid(), form.errors
    assert form.cleaned_data["name"] == name


def test_typed_name_is_kept():
    form = _form(SWISS, swiss_rounds=3)
    assert form.is_valid(), form.errors
    assert form.cleaned_data["name"] == "X"


def test_name_input_carries_the_per_type_defaults_for_js():
    attrs = StageForm().fields["name"].widget.attrs
    assert '"swiss": "Swiss"' in attrs["data-stage-name-defaults"]


def test_edit_form_keeps_the_name_required_and_unsuggested():
    stage = StageFactory(stage_type=SWISS, name="Swiss")
    form = StageForm(data={"name": "", "stage_type": SE, "se_bracket_size": 4}, instance=stage)
    assert not form.is_valid()
    assert "name" in form.errors
    assert "data-stage-name-defaults" not in form.fields["name"].widget.attrs


def test_rerendered_create_form_does_not_offer_the_js_name_swap():
    form = StageForm(data={"name": "Swiss", "stage_type": SWISS})
    assert not form.is_valid()
    assert "data-stage-name-defaults" not in form.fields["name"].widget.attrs
