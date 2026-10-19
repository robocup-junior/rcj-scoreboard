import pytest

from core.models import Region
from core.regions import RCJ_REGIONS, sync_regions
from core.tests.factories import RegionAdminFactory, RegionFactory, TournamentFactory

pytestmark = pytest.mark.django_db


def test_sync_creates_every_listed_region_and_is_idempotent():
    Region.objects.all().delete()
    sync_regions()
    sync_regions()
    assert sorted(Region.objects.values_list("slug", flat=True)) == sorted(
        slug for _, slug, _ in RCJ_REGIONS
    )
    assert [str(code) for code in Region.objects.get(slug="usa").country_codes] == ["US"]


def test_sync_restores_listed_names_and_countries():
    Region.objects.filter(slug="germany").update(name="Deutschland", country_codes=["AT"])
    sync_regions()
    germany = Region.objects.get(slug="germany")
    assert germany.name == "Germany"
    assert [str(code) for code in germany.country_codes] == ["DE"]


def test_sync_deletes_unlisted_regions_unless_referenced():
    unused = RegionFactory()
    with_tournament = TournamentFactory().region
    with_admin = RegionAdminFactory().region
    sync_regions()
    assert not Region.objects.filter(pk=unused.pk).exists()
    assert Region.objects.filter(pk__in=[with_tournament.pk, with_admin.pk]).count() == 2


def test_sync_adopts_a_region_that_already_has_the_name():
    Region.objects.filter(slug="germany").delete()
    custom = TournamentFactory(region=RegionFactory(name="Germany", slug="custom-germany")).region
    sync_regions()
    custom.refresh_from_db()
    assert custom.slug == "germany"
    assert Region.objects.filter(name="Germany").count() == 1


def test_sync_skips_when_region_models_are_not_migrated_yet():
    class NoModels:
        def get_model(self, app_label, model_name):
            raise LookupError(model_name)

    Region.objects.all().delete()
    sync_regions(NoModels())
    assert not Region.objects.exists()


def test_sync_renames_a_kept_region_holding_a_listed_name_another_slug_claims():
    Region.objects.filter(slug="germany").update(name="Deutschland")
    custom = TournamentFactory(region=RegionFactory(name="Germany", slug="custom-germany")).region
    sync_regions()
    custom.refresh_from_db()
    assert Region.objects.get(slug="germany").name == "Germany"
    assert custom.name == "Germany (custom-germany)"
