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
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db

RR, SWISS, SE = STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SWISS, STAGE_TYPE_SINGLE_ELIM


def _form(stage_type, instance=None, **extra):
    name = instance.name if instance else "X"
    return StageForm(data={"name": name, "stage_type": stage_type, **extra}, instance=instance)


def _config_values(stage):
    config = SoccerStageConfig.objects.get(stage=stage)
    return config.rr_legs, config.swiss_rounds, config.se_bracket_size


@pytest.mark.parametrize(
    ("stage_type", "extra"),
    [
        (SWISS, {"swiss_rounds": 99}),  # no cap before the stage has entries
        (RR, {"rr_legs": 1, "swiss_rounds": 0}),
    ],
)
def test_valid(stage_type, extra):
    form = _form(stage_type, **extra)
    assert form.is_valid(), form.errors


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
        stage=stage, se_bracket_size=4, seed_source_stage=source, takes_to_place=4
    )
    form = _form(SE, instance=stage, se_bracket_size=8)
    assert form.is_valid(), form.errors
    form.save()
    config = SoccerStageConfig.objects.get(stage=stage)
    assert (config.se_bracket_size, config.seed_source_stage, config.takes_to_place) == (
        8,
        source,
        8,  # the places follow the knockout size (derived)
    )


def test_edit_form_prefills_existing_config_value():
    stage = StageFactory(stage_type=SE)
    SoccerStageConfig.objects.create(stage=stage, se_bracket_size=16)
    assert StageForm(instance=stage).initial["se_bracket_size"] == "16"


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


def test_knockout_choices_say_what_the_stage_plays():
    labels = [label for _, label in StageForm().fields["se_bracket_size"].choices if label][:8]
    assert labels == [
        "Final (2 teams)",
        "Semi-finals (4 teams, the semis only)",
        "Quarter-finals (8 teams, the quarters only)",
        "Round of 16 (16 teams, that round only)",
        "Page playoff (1st waits in the final; 2nd plays 3rd)",
        "Bracket of 4 (plays through to the final)",
        "Bracket of 8 (plays through to the final)",
        "Bracket of 16 (plays through to the final)",
    ]


@pytest.mark.parametrize(
    ("choice", "third", "stored"),
    [
        ("page_playoff", True, ("page_playoff", 4, True)),
        ("page_playoff", False, ("page_playoff", 3, False)),
        # The Final with the third-place tick is a final and a small final of four teams;
        # without it, a plain final of two.
        ("2", True, ("final_third", 4, True)),
        ("2", False, ("bracket", 2, False)),
        ("4", False, ("bracket", 4, False)),
        # A single round never plays a third-place match, even when the box was ticked.
        ("round:4", True, ("single_round", 4, False)),
        ("round:16", False, ("single_round", 16, False)),
    ],
)
def test_save_maps_the_knockout_choice_to_format_and_size(choice, third, stored):
    stage = StageFactory(stage_type=SE)
    extra = {"third_place_match": "on"} if third else {}
    form = _form(SE, instance=stage, se_bracket_size=choice, **extra)
    assert form.is_valid(), form.errors
    form.save()
    config = SoccerStageConfig.objects.get(stage=stage)
    assert (config.knockout_format, config.se_bracket_size, config.third_place_match) == stored


def test_switching_a_stage_back_to_a_bracket_resets_the_format():
    stage = StageFactory(stage_type=SE)
    SoccerStageConfig.objects.create(
        stage=stage, se_bracket_size=3, knockout_format="page_playoff", third_place_match=False
    )
    form = _form(SE, instance=stage, se_bracket_size="8")
    assert form.is_valid(), form.errors
    form.save()
    config = SoccerStageConfig.objects.get(stage=stage)
    assert (config.knockout_format, config.se_bracket_size) == ("bracket", 8)


def test_other_stage_types_always_store_the_bracket_format():
    stage = StageFactory(stage_type=SE)
    SoccerStageConfig.objects.create(
        stage=stage, se_bracket_size=3, knockout_format="page_playoff", third_place_match=False
    )
    stage.stage_type = RR
    form = _form(RR, instance=stage, rr_legs=1)
    assert form.is_valid(), form.errors
    form.save()
    config = SoccerStageConfig.objects.get(stage=stage)
    assert (config.knockout_format, config.rr_legs, config.se_bracket_size) == ("bracket", 1, None)


@pytest.mark.parametrize(
    ("knockout_format", "size", "choice"),
    [("bracket", 8, "8"), ("page_playoff", 4, "page_playoff"), ("final_third", 4, "2")],
)
def test_edit_form_preselects_the_stored_knockout(knockout_format, size, choice):
    stage = StageFactory(stage_type=SE)
    SoccerStageConfig.objects.create(
        stage=stage, se_bracket_size=size, knockout_format=knockout_format
    )
    assert StageForm(instance=stage).initial["se_bracket_size"] == choice


def test_unknown_knockout_choice_is_refused():
    form = _form(SE, se_bracket_size="3")
    assert not form.is_valid()
    assert "se_bracket_size" in form.errors


@pytest.mark.parametrize("checked", [True, False])
def test_save_stores_the_third_place_choice(checked):
    stage = StageFactory(stage_type=SE)
    extra = {"third_place_match": "on"} if checked else {}
    form = _form(SE, instance=stage, se_bracket_size=4, **extra)
    assert form.is_valid(), form.errors
    form.save()
    assert SoccerStageConfig.objects.get(stage=stage).third_place_match is checked


def test_non_knockout_save_leaves_the_stored_third_place_choice():
    stage = StageFactory(stage_type=RR)
    SoccerStageConfig.objects.create(stage=stage, rr_legs=1, third_place_match=False)
    form = _form(RR, instance=stage, rr_legs=2)
    assert form.is_valid(), form.errors
    form.save()
    assert SoccerStageConfig.objects.get(stage=stage).third_place_match is False


def test_edit_form_prefills_the_third_place_choice_from_the_config():
    stage = StageFactory(stage_type=SE)
    SoccerStageConfig.objects.create(stage=stage, se_bracket_size=4, third_place_match=False)
    form = StageForm(instance=stage)
    assert form.initial["third_place_match"] is False
    assert not form.fields["third_place_match"].disabled


def test_third_place_choice_is_locked_once_fixtures_exist():
    stage = StageFactory(stage_type=SE)
    SoccerStageConfig.objects.create(stage=stage, se_bracket_size=4, third_place_match=True)
    MatchFactory(stage=stage)
    # The unchecked box a locked field posts must not turn the stored value off.
    form = _form(SE, instance=stage, se_bracket_size=4)
    field = form.fields["third_place_match"]
    assert field.disabled
    assert "unlock the team list" in field.help_text
    assert 'data-locked="true"' in str(form["third_place_match"])
    assert form.is_valid(), form.errors
    form.save()
    assert SoccerStageConfig.objects.get(stage=stage).third_place_match is True


def test_unlocked_third_place_choice_carries_no_lock_marker():
    form = _form(SE, instance=StageFactory(stage_type=SE), se_bracket_size=4)
    assert "data-locked" not in str(form["third_place_match"])
