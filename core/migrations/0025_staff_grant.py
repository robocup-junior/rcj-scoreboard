import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0024_rename_venue_to_field"),
    ]

    operations = [
        migrations.CreateModel(
            name="StaffGrant",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("role", models.CharField(max_length=40)),
                (
                    "subleague",
                    models.CharField(
                        blank=True,
                        help_text=(
                            "Rescue sub-league group (core.roles.RESCUE_GROUPS); "
                            "only without a league."
                        ),
                        max_length=16,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "granted_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "league",
                    models.ForeignKey(
                        blank=True,
                        help_text="Empty: every league of the role's sport (or of ``subleague``).",
                        null=True,
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="staff_grants",
                        to="core.league",
                    ),
                ),
                (
                    "tournament",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="staff_grants",
                        to="core.tournament",
                    ),
                ),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="staff_grants",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        condition=models.Q(("league__isnull", False)),
                        fields=("user", "tournament", "role", "league"),
                        name="core_staffgrant_league_uniq",
                    ),
                    models.UniqueConstraint(
                        condition=models.Q(("league__isnull", True)),
                        fields=("user", "tournament", "role", "subleague"),
                        name="core_staffgrant_sport_uniq",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("league__isnull", True), ("subleague", ""), _connector="OR"
                        ),
                        name="core_staffgrant_league_or_subleague",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                (
                                    "role__in",
                                    ("rescue.committee", "rescue.reviewer", "soccer.committee"),
                                ),
                                _negated=True,
                            ),
                            models.Q(("league__isnull", True), ("subleague", "")),
                            _connector="OR",
                        ),
                        name="core_staffgrant_whole_sport_roles",
                    ),
                ],
            },
        ),
    ]
