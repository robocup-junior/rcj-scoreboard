"""Default roles and a join link's preset roles become role lists (filled by ``0082``)."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0080_role_sport_backfill")]

    operations = [
        migrations.AddField(
            model_name="tournament",
            name="default_roles",
            field=models.ManyToManyField(blank=True, related_name="+", to="core.role"),
        ),
        migrations.AddField(
            model_name="joinlink",
            name="roles",
            field=models.ManyToManyField(
                blank=True,
                help_text="The roles pre-ticked when the request is approved. Never includes host.",
                related_name="join_links",
                to="core.role",
            ),
        ),
    ]
