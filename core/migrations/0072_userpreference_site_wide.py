import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0071_drop_handin_link"),
    ]

    operations = [
        migrations.AlterField(
            model_name="userpreference",
            name="tournament",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="user_preferences",
                to="core.tournament",
            ),
        ),
        migrations.AddConstraint(
            model_name="userpreference",
            constraint=models.UniqueConstraint(
                condition=models.Q(("tournament__isnull", True)),
                fields=("user", "key"),
                name="core_userpreference_user_key_site",
            ),
        ),
    ]
