"""A referee hangs on a Person (filled in ``0071``, required and the old identity fields dropped
in ``0072``)."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0083_drop_staff_grant"),
        ("soccer", "0069_drop_inspection_models"),
    ]

    operations = [
        migrations.AddField(
            model_name="referee",
            name="person",
            field=models.OneToOneField(
                null=True,
                on_delete=django.db.models.deletion.RESTRICT,
                related_name="referee",
                to="core.person",
            ),
        ),
    ]
