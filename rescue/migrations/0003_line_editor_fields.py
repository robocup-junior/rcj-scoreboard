# Generated for the CMS-compatible Rescue Line map editor migration.

import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("rescue", "0002_tournament_scope_and_map_dims"),
    ]

    operations = [
        migrations.AddField(
            model_name="rescuemap",
            name="height",
            field=models.PositiveSmallIntegerField(
                default=1, validators=[django.core.validators.MinValueValidator(1)]
            ),
        ),
        migrations.AddField(
            model_name="rescuemap",
            name="live_victims",
            field=models.PositiveSmallIntegerField(
                default=2, validators=[django.core.validators.MinValueValidator(0)]
            ),
        ),
        migrations.AddField(
            model_name="rescuemap",
            name="dead_victims",
            field=models.PositiveSmallIntegerField(
                default=1, validators=[django.core.validators.MinValueValidator(0)]
            ),
        ),
    ]
