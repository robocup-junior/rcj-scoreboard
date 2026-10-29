"""Store region slugs from ``core.regions`` instead of FKs to a Region table (issue #222).

Each existing Tournament and RegionAdmin row keeps its region: the old ``Region.slug`` is
copied into a temporary column before the foreign keys and the Region table are dropped.
An old region whose slug is not in ``core.regions`` is matched by name instead. If a region
that some row still uses matches neither, the migration stops and names it, so the operator can add it to
``core.regions`` (or reassign its rows) instead of having its tournaments and admin grants
silently moved to another region. If two old regions map to the same slug, a user's
duplicate grants are merged, keeping the earliest, so the ``(user, region)`` unique
constraint can be re-added.

The reverse is schema-only: it restores the old non-null region foreign keys without
values, so rolling back works only while ``core_tournament`` and ``core_regionadmin`` are
empty.
"""

from django.db import migrations, models

import core.regions


def _new_slug(old_region):
    if old_region.slug in core.regions.REGIONS:
        return old_region.slug
    by_name = {region.name.casefold(): region.slug for region in core.regions.RCJ_REGIONS}
    return by_name.get(old_region.name.casefold())


def copy_region_slugs(apps, schema_editor):
    Region = apps.get_model("core", "Region")
    Tournament = apps.get_model("core", "Tournament")
    RegionAdmin = apps.get_model("core", "RegionAdmin")

    mapping = {}
    unknown = []
    used = Region.objects.filter(
        models.Q(pk__in=Tournament.objects.values("region_id"))
        | models.Q(pk__in=RegionAdmin.objects.values("region_id"))
    )
    for old_region in used:
        new_slug = _new_slug(old_region)
        if new_slug is None:
            unknown.append(f"{old_region.name!r} (slug {old_region.slug!r})")
        mapping[old_region.pk] = new_slug
    if unknown:
        raise RuntimeError(
            "Migration core.0027 cannot map these regions to a slug in core/regions.py: "
            + ", ".join(unknown)
            + ". Add them to RCJ_REGIONS, or move their tournaments and admin grants to a "
            "known region, then run the migration again."
        )

    for old_pk, new_slug in mapping.items():
        Tournament.objects.filter(region_id=old_pk).update(region_slug=new_slug)
        RegionAdmin.objects.filter(region_id=old_pk).update(region_slug=new_slug)

    seen = set()
    duplicates = []
    for grant in RegionAdmin.objects.order_by("granted_at", "pk"):
        key = (grant.user_id, grant.region_slug)
        if key in seen:
            duplicates.append(grant.pk)
        else:
            seen.add(key)
    RegionAdmin.objects.filter(pk__in=duplicates).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0026_remove_editor_membership"),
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
        migrations.RunPython(copy_region_slugs, migrations.RunPython.noop),
        migrations.RemoveField(model_name="tournament", name="region"),
        migrations.RemoveField(model_name="regionadmin", name="region"),
        migrations.DeleteModel(name="Region"),
        migrations.RenameField(model_name="tournament", old_name="region_slug", new_name="region"),
        migrations.RenameField(
            model_name="regionadmin", old_name="region_slug", new_name="region"
        ),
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
