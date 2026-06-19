import pytest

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
