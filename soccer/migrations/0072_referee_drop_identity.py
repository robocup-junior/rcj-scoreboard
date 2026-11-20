"""A referee's name, e-mail, account and notes are its person's now (``0071``); the parked
``login_roles`` became role assignments."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("soccer", "0071_referee_person_backfill"),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="referee",
            options={
                "ordering": [
                    models.OrderBy(models.F("experience_level"), descending=True, nulls_last=True),
                    "person__last_name",
                    "person__first_name",
                    "id",
                ]
            },
        ),
        migrations.RemoveConstraint(
            model_name="referee", name="referee_one_account_per_tournament"
        ),
        migrations.RemoveConstraint(
            model_name="referee", name="referee_one_login_email_per_tournament"
        ),
        migrations.RemoveField(model_name="referee", name="first_name"),
        migrations.RemoveField(model_name="referee", name="last_name"),
        migrations.RemoveField(model_name="referee", name="notes"),
        migrations.RemoveField(model_name="referee", name="login_email"),
        migrations.RemoveField(model_name="referee", name="login_roles"),
        migrations.RemoveField(model_name="referee", name="user"),
        migrations.AlterField(
            model_name="referee",
            name="person",
            field=models.OneToOneField(
                on_delete=django.db.models.deletion.RESTRICT,
                related_name="referee",
                to="core.person",
            ),
        ),
    ]
