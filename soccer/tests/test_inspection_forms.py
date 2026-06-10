import pytest

from soccer.inspection_forms import LeagueInspectionProfileForm, RobotPhotoForm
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
