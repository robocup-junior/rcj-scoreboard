"""The application fields a volunteer request carried: the join link and whether they offer to
referee. Schema only, so Postgres builds the indexes before 0077 writes rows."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0075_person"),
    ]

    operations = [
        migrations.AddField(
            model_name="person",
            name="join_link",
            field=models.ForeignKey(
                blank=True,
                help_text="The join link they applied through, if any.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="people",
                to="core.joinlink",
            ),
        ),
        migrations.AddField(
            model_name="person",
            name="wants_referee",
            field=models.BooleanField(
                default=False,
                help_text="They offered to referee: approving them also makes them a referee.",
            ),
        ),
    ]
