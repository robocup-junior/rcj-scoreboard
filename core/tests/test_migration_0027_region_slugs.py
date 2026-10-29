import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("core", "0026_remove_editor_membership")]
AFTER = [("core", "0027_region_slugs_in_code")]

pytestmark = pytest.mark.django_db(transaction=True)


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


@pytest.fixture
def old_apps():
    apps = _migrate(BEFORE)
    yield apps
    executor = MigrationExecutor(connection)
    if AFTER[0] not in executor.loader.applied_migrations:
        # The migration under test did not run (or failed): drop the old-schema rows so
        # migrating forward cannot fail again and leave this database on the old schema.
        for model in ("Tournament", "RegionAdmin", "Region"):
            apps.get_model("core", model).objects.all().delete()
    _migrate(executor.loader.graph.leaf_nodes())


def _tournament(apps, slug, region):
    return apps.get_model("core", "Tournament").objects.create(
        name=slug, slug=slug, region=region, start_date="2026-01-01", end_date="2026-01-02"
    )


def test_copies_region_slugs_and_merges_duplicate_grants(old_apps):
    Region = old_apps.get_model("core", "Region")
    User = old_apps.get_model("core", "User")
    RegionAdmin = old_apps.get_model("core", "RegionAdmin")
    slovakia = Region.objects.create(name="Slovakia", slug="slovakia")
    # Not a slug in core.regions, but its name matches "Republic of Korea".
    korea = Region.objects.create(name="Republic of Korea", slug="korea")
    # Maps to "slovakia" too, so a user holding both grants ends up with a duplicate.
    slovakia_by_name = Region.objects.create(name="SLOVAKIA", slug="sk-old")
    user = User.objects.create(email="admin@example.com")
    other = User.objects.create(email="other@example.com")
    _tournament(old_apps, "sk-open", slovakia)
    _tournament(old_apps, "kr-open", korea)
    kept = RegionAdmin.objects.create(user=user, region=slovakia)
    RegionAdmin.objects.create(user=user, region=korea)
    RegionAdmin.objects.create(user=user, region=slovakia_by_name)
    RegionAdmin.objects.create(user=other, region=korea)

    new_apps = _migrate(AFTER)

    Tournament = new_apps.get_model("core", "Tournament")
    assert dict(Tournament.objects.values_list("slug", "region")) == {
        "sk-open": "slovakia",
        "kr-open": "republic-of-korea",
    }
    NewRegionAdmin = new_apps.get_model("core", "RegionAdmin")
    grants = NewRegionAdmin.objects.values_list("user__email", "region")
    assert sorted(grants) == [
        ("admin@example.com", "republic-of-korea"),
        ("admin@example.com", "slovakia"),
        ("other@example.com", "republic-of-korea"),
    ]
    # The earliest of the two merged Slovakia grants is the one kept.
    kept_after = NewRegionAdmin.objects.get(user__email="admin@example.com", region="slovakia")
    assert kept_after.pk == kept.pk


def test_unknown_region_stops_the_migration(old_apps):
    Region = old_apps.get_model("core", "Region")
    atlantis = Region.objects.create(name="Atlantis", slug="atlantis")
    # Unused unknown regions are dropped with the table and do not block the migration.
    Region.objects.create(name="Lemuria", slug="lemuria")
    _tournament(old_apps, "atl-open", atlantis)

    with pytest.raises(RuntimeError) as excinfo:
        _migrate(AFTER)

    assert "'Atlantis' (slug 'atlantis')" in str(excinfo.value)
    assert "Lemuria" not in str(excinfo.value)
