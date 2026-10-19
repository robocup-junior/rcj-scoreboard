"""Store region slugs from ``core.regions`` instead of FKs to a Region table (issue #222).

Each Region row maps to the listed region with its slug, else the one with its name.
Tournaments in an unmatched region move to "global"; admin grants on an unmatched region
are dropped, not moved, so they never widen into Global. A user holding two grants that
land on the same slug keeps the oldest.
"""

from django.db import migrations, models

import core.regions


def regions_to_slugs(apps, schema_editor):
    from core.regions import REGIONS

    Region = apps.get_model("core", "Region")
    Tournament = apps.get_model("core", "Tournament")
    RegionAdmin = apps.get_model("core", "RegionAdmin")
    by_name = {region.name.casefold(): slug for slug, region in REGIONS.items()}
    slug_for = {
        region.pk: region.slug if region.slug in REGIONS else by_name.get(region.name.casefold())
        for region in Region.objects.all()
    }
    for pk, slug in slug_for.items():
        Tournament.objects.filter(region_id=pk).update(region_slug=slug or "global")
    granted = set()
    for grant in RegionAdmin.objects.order_by("granted_at", "pk"):
        key = (grant.user_id, slug_for[grant.region_id])
        if key[1] is None or key in granted:
            grant.delete()
            continue
        granted.add(key)
        grant.region_slug = key[1]
        grant.save(update_fields=["region_slug"])


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0024_rename_venue_to_field"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="regionadmin", name="core_regionadmin_user_region_uniq"
        ),
        migrations.AddField(
            model_name="tournament",
            name="region_slug",
            field=models.CharField(default="global", max_length=50),
        ),
        migrations.AddField(
            model_name="regionadmin",
            name="region_slug",
            field=models.CharField(default="global", max_length=50),
        ),
        migrations.RunPython(regions_to_slugs),
        migrations.RemoveField(model_name="tournament", name="region"),
        migrations.RemoveField(model_name="regionadmin", name="region"),
        migrations.DeleteModel(name="Region"),
        migrations.RenameField(model_name="tournament", old_name="region_slug", new_name="region"),
        migrations.RenameField(model_name="regionadmin", old_name="region_slug", new_name="region"),
        migrations.AlterField(
            model_name="tournament",
            name="region",
            field=models.CharField(
                choices=core.regions.region_choices, db_index=True, max_length=50
            ),
        ),
        migrations.AlterField(
            model_name="regionadmin",
            name="region",
            field=models.CharField(choices=core.regions.region_choices, max_length=50),
        ),
        migrations.AddConstraint(
            model_name="regionadmin",
            constraint=models.UniqueConstraint(
                fields=("user", "region"), name="core_regionadmin_user_region_uniq"
            ),
        ),
    ]
