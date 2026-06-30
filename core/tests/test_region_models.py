"""Verify core.Region and core.RegionAdmin models."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db.models import ProtectedError

from core.models import Region
from core.models import RegionAdmin as RegionAdminModel
from core.tests.factories import RegionAdminFactory, RegionFactory, UserFactory

# ---------------------------------------------------------------------------
# Region — field behavior
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_region_created_with_required_fields():
    region = RegionFactory()
    assert region.pk is not None
    assert region.name
    assert region.slug
    assert region.created_at is not None


@pytest.mark.django_db
def test_region_country_codes_stores_and_retrieves():
    region = RegionFactory(country_codes=["DE", "AT", "CH"])
    region.refresh_from_db()
    assert "DE" in region.country_codes
    assert "AT" in region.country_codes
    assert "CH" in region.country_codes


@pytest.mark.django_db
def test_region_country_codes_defaults_to_empty():
    region = RegionFactory()
    region.refresh_from_db()
    assert list(region.country_codes) == []


@pytest.mark.django_db
def test_region_str_returns_name():
    region = RegionFactory(name="Asia Pacific")
    assert str(region) == "Asia Pacific"


@pytest.mark.django_db
def test_seed_default_region_is_idempotent_and_guarded():
    # Issue #101: the data migration seeds one "Global" region only when none
    # exist, and never duplicates it.
    import importlib

    from django.apps import apps

    mod = importlib.import_module("core.migrations.0016_seed_default_region")
    Region.objects.all().delete()  # simulate a brand-new install

    mod.seed_default_region(apps, None)
    assert list(Region.objects.values_list("slug", flat=True)) == ["global"]

    mod.seed_default_region(apps, None)  # rerun: regions now exist -> no-op
    assert Region.objects.filter(slug="global").count() == 1


@pytest.mark.django_db
def test_region_default_ordering_is_by_name():
    RegionFactory(name="Zebra")
    RegionFactory(name="Alpha")
    RegionFactory(name="Middle")
    # The migration-seeded default region (issue #101) may also be present, so
    # assert the result is globally name-sorted and the created rows keep their
    # relative order rather than assuming an otherwise-empty table.
    names = list(Region.objects.values_list("name", flat=True))
    assert names == sorted(names)
    created = [n for n in names if n in {"Zebra", "Alpha", "Middle"}]
    assert created == ["Alpha", "Middle", "Zebra"]


# ---------------------------------------------------------------------------
# Region — validation
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_region_rejects_blank_name_on_full_clean():
    region = RegionFactory.build(name="")
    with pytest.raises(ValidationError) as exc_info:
        region.full_clean()
    assert "name" in exc_info.value.message_dict


@pytest.mark.django_db
def test_region_rejects_blank_slug_on_full_clean():
    region = RegionFactory.build(slug="")
    with pytest.raises(ValidationError) as exc_info:
        region.full_clean()
    assert "slug" in exc_info.value.message_dict


@pytest.mark.django_db
def test_region_rejects_invalid_slug_on_full_clean():
    region = RegionFactory.build(slug="NOT VALID!!!")
    with pytest.raises(ValidationError) as exc_info:
        region.full_clean()
    assert "slug" in exc_info.value.message_dict


@pytest.mark.django_db
def test_region_rejects_invalid_country_code_on_full_clean():
    region = RegionFactory.build(country_codes=["XX"])
    with pytest.raises(ValidationError) as exc_info:
        region.full_clean()
    assert "country_codes" in exc_info.value.message_dict


# ---------------------------------------------------------------------------
# Region — uniqueness constraints
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_region_name_uniqueness_enforced():
    RegionFactory(name="Europe", slug="europe")
    with pytest.raises(IntegrityError):
        RegionFactory(name="Europe", slug="europe-2")


@pytest.mark.django_db(transaction=True)
def test_region_slug_uniqueness_enforced():
    RegionFactory(name="Europe", slug="europe")
    with pytest.raises(IntegrityError):
        RegionFactory(name="Europe 2", slug="europe")


# ---------------------------------------------------------------------------
# RegionAdmin — creation
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_region_admin_created_with_user_and_region():
    ra = RegionAdminFactory()
    assert ra.pk is not None
    assert ra.user is not None
    assert ra.region is not None
    assert ra.granted_at is not None


@pytest.mark.django_db
def test_region_admin_str_includes_user_and_region():
    user = UserFactory(email="alice@example.test")
    region = RegionFactory(name="Europe")
    ra = RegionAdminFactory(user=user, region=region)
    result = str(ra)
    assert "alice@example.test" in result
    assert "Europe" in result


# ---------------------------------------------------------------------------
# RegionAdmin — uniqueness constraint
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_cannot_add_same_user_twice_as_admin_of_same_region():
    user = UserFactory()
    region = RegionFactory()
    RegionAdminFactory(user=user, region=region)
    with pytest.raises(IntegrityError):
        RegionAdminFactory(user=user, region=region)


@pytest.mark.django_db
def test_same_user_can_admin_different_regions():
    user = UserFactory()
    ra1 = RegionAdminFactory(user=user)
    ra2 = RegionAdminFactory(user=user)
    assert ra1.region != ra2.region


@pytest.mark.django_db
def test_same_region_can_have_different_admins():
    region = RegionFactory()
    ra1 = RegionAdminFactory(region=region)
    ra2 = RegionAdminFactory(region=region)
    assert ra1.user != ra2.user


# ---------------------------------------------------------------------------
# RegionAdmin — FK behavior
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_deleting_user_cascades_to_region_admin():
    ra = RegionAdminFactory()
    user = ra.user
    user.delete()
    assert not RegionAdminModel.objects.filter(pk=ra.pk).exists()


@pytest.mark.django_db
def test_deleting_region_blocked_while_admins_exist():
    """Region FK uses PROTECT — cannot delete a region that has admins."""
    ra = RegionAdminFactory()
    region = ra.region
    with pytest.raises(ProtectedError):
        region.delete()


@pytest.mark.django_db
def test_deleting_region_succeeds_when_no_admins():
    region = RegionFactory()
    pk = region.pk
    region.delete()
    assert not Region.objects.filter(pk=pk).exists()
