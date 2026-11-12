import django.db.models.deletion
import django.db.models.functions.comparison
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("core", "0041_team_follow"),
    ]

    operations = [
        migrations.AddField(
            model_name="notifieditemstate",
            name="reminded_points",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.CreateModel(
            name="ReminderRule",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("category", models.CharField(blank=True, max_length=40)),
                ("discipline", models.CharField(blank=True, max_length=16)),
                ("item_key", models.CharField(blank=True, max_length=80)),
                ("reminders", models.JSONField(blank=True, default=list)),
                ("minimum", models.JSONField(blank=True, default=list)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "league",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="+",
                        to="core.league",
                    ),
                ),
                (
                    "set_by",
                    models.ForeignKey(
                        blank=True,
                        editable=False,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "team",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="+",
                        to="core.team",
                    ),
                ),
                (
                    "tournament",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="reminder_rules",
                        to="core.tournament",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        models.F("tournament"),
                        models.F("category"),
                        models.F("discipline"),
                        django.db.models.functions.comparison.Coalesce("league", 0),
                        django.db.models.functions.comparison.Coalesce("team", 0),
                        models.F("item_key"),
                        name="core_reminderrule_unique_selectors",
                    )
                ],
            },
        ),
    ]
