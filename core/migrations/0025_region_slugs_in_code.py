"""Store region slugs from ``core.regions`` instead of FKs to a Region table (issue #222).

There is no deployment with data yet, so nothing is converted: existing rows get "global".
The reverse is schema-only too: it restores the old non-null region foreign keys without
values, so rolling back works only while ``core_tournament`` and ``core_regionadmin`` are
empty.
"""

from django.db import migrations, models

import core.regions


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0024_rename_venue_to_field"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="regionadmin", name="core_regionadmin_user_region_uniq"
        ),
        migrations.RemoveField(model_name="tournament", name="region"),
        migrations.RemoveField(model_name="regionadmin", name="region"),
        migrations.DeleteModel(name="Region"),
        migrations.AddField(
            model_name="tournament",
            name="region",
            field=models.CharField(
                choices=core.regions.region_choices,
                db_index=True,
                default="global",
                max_length=50,
            ),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name="regionadmin",
            name="region",
            field=models.CharField(
                choices=core.regions.region_choices, default="global", max_length=50
            ),
            preserve_default=False,
        ),
        migrations.AddConstraint(
            model_name="regionadmin",
            constraint=models.UniqueConstraint(
                fields=("user", "region"), name="core_regionadmin_user_region_uniq"
            ),
        ),
    ]
