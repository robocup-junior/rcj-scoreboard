"""Seed a single default Region on installs that have none (issue #101).

Without at least one Region, the tournament-create and CatiGoal-import flows
are unusable: the region field is required but the picker is empty, so even a
superuser cannot proceed until a Region is hand-created in the Django admin.

Guarded on "zero regions exist", so it is a no-op on any database that already
has regions (existing deployments are untouched). The reverse is intentionally
a no-op: the seeded region may have acquired tournaments/admins (PROTECT), and
deleting operator data on unmigrate would be surprising.
"""

from django.db import migrations

DEFAULT_REGION_NAME = "Global"
DEFAULT_REGION_SLUG = "global"


def seed_default_region(apps, schema_editor):
    Region = apps.get_model("core", "Region")
    if not Region.objects.exists():
        Region.objects.create(name=DEFAULT_REGION_NAME, slug=DEFAULT_REGION_SLUG)


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0015_alter_venue_short_name"),
    ]

    operations = [
        migrations.RunPython(seed_default_region, migrations.RunPython.noop),
    ]
