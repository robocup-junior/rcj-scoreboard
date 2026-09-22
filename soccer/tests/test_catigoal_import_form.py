import pytest

from core.forms.catigoal import CatigoalImportForm
from core.models import RegionAdmin
from core.tests.factories import RegionFactory, UserFactory


@pytest.mark.django_db
def test_form_region_picker_scoped_to_admin():
    u = UserFactory()
    r1 = RegionFactory()
    RegionFactory()  # a second region the user does NOT administer
    RegionAdmin.objects.create(user=u, region=r1)
    form = CatigoalImportForm(user=u)
    assert list(form.fields["region"].queryset) == [r1]


@pytest.mark.django_db
def test_form_rejects_region_user_does_not_administer():
    u = UserFactory()
    r = RegionFactory()  # u is NOT an admin of r
    form = CatigoalImportForm(
        data={
            "slug": "RCJI25",
            "region": r.pk,
            "points_win": 3,
            "points_draw": 1,
            "points_loss": 0,
        },
        user=u,
    )
    assert not form.is_valid()
    assert "region" in form.errors


@pytest.mark.django_db
def test_form_valid_for_region_admin():
    u = UserFactory()
    r = RegionFactory()
    RegionAdmin.objects.create(user=u, region=r)
    form = CatigoalImportForm(
        data={
            "slug": "RCJI25",
            "region": r.pk,
            "points_win": 3,
            "points_draw": 1,
            "points_loss": 0,
            "default_country": "BR",
        },
        user=u,
    )
    assert form.is_valid(), form.errors
    assert form.cleaned_data["default_country"] == "BR"
    assert form.cleaned_data["slug"] == "RCJI25"
