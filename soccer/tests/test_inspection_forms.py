import pytest

from soccer.inspection_forms import (
    LeagueInspectionProfileForm,
    ModuleForm,
    RobotPhotoForm,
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
