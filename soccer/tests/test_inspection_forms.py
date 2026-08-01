import pytest

from core.models import League
from core.tests.factories import LeagueFactory
from soccer.inspection_forms import (
    LeagueInspectionProfileForm,
    ModuleForm,
    RobotPhotoForm,
    build_inspection_form_class,
)
from soccer.models import LeagueInspectionProfile

pytestmark = pytest.mark.django_db


def test_profile_form_valid():
    form = LeagueInspectionProfileForm(
        data={"category": LeagueInspectionProfile.Category.VISION, "robots_per_team": 2}
    )
    assert form.is_valid(), form.errors


def test_profile_form_rejects_zero_robots():
    form = LeagueInspectionProfileForm(
        data={"category": LeagueInspectionProfile.Category.VISION, "robots_per_team": 0}
    )
    assert not form.is_valid()
    assert "robots_per_team" in form.errors


def test_profile_form_soccer_requires_category_and_keeps_soccer_choices():
    league = LeagueFactory(league_type=League.Type.SOCCER)
    form = LeagueInspectionProfileForm(data={"robots_per_team": 2}, league=league)

    assert not form.is_valid()
    assert "category" in form.errors
    assert {choice[0] for choice in form.fields["category"].choices if choice[0]} == {
        LeagueInspectionProfile.Category.VISION,
        LeagueInspectionProfile.Category.INFRARED,
    }


@pytest.mark.parametrize(
    ("league_type", "expected_category"),
    [
        (League.Type.RESCUE, League.Type.RESCUE),
        (League.Type.ONSTAGE, League.Type.ONSTAGE),
    ],
)
def test_profile_form_non_soccer_without_category_uses_fixed_profile(
    league_type, expected_category
):
    league = LeagueFactory(league_type=league_type)
    form = LeagueInspectionProfileForm(data={}, league=league)

    assert form.is_valid(), form.errors
    profile = form.save(commit=False)
    assert profile.category == expected_category
    assert profile.robots_per_team == 1


def test_photo_form_requires_image():
    form = RobotPhotoForm(data={"caption": "front"}, files={})
    assert not form.is_valid()
    assert "image" in form.errors


def test_module_form_accepts_unseparated_mac():
    form = ModuleForm(data={"mac_address": "a1b2c3d4e5f6", "label": "", "module_type": "comm"})
    # Normalisation happens on model save; the form-level field allows up to
    # 17 chars and the model validator runs on save. The raw 12-char input is
    # accepted by the form (no separators), then normalised on save.
    assert form.is_valid(), form.errors


def test_result_has_no_preselected_choice():
    """An untouched form must not certify the robot: the result select
    starts blank and blank is rejected, so Pass is an explicit choice."""
    form_class = build_inspection_form_class("vision")
    assert form_class().fields["result"].choices[0][0] == ""
    form = form_class({"result": ""})
    assert not form.is_valid()
    assert "result" in form.errors


def test_negative_measurement_is_rejected():
    # voltage_v is the surviving numeric criterion (shared across categories)
    # now that the dimension fields are pass/fail; a sign typo must still be
    # rejected rather than recorded as a passing measurement.
    form_class = build_inspection_form_class("vision")
    form = form_class({"crit_voltage_v": "-21", "result": "pass"})
    assert not form.is_valid()
    assert "crit_voltage_v" in form.errors
