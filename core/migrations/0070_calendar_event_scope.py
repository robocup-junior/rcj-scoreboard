"""One calendar event model, step 1 of 3: the scope and venue fields on ``TeamEvent``.

``TeamEvent`` becomes the single calendar event (it also takes over the old ``EventBlock``,
see 0071): a ``disciplines`` scope next to its leagues and teams, an "info only" tick, the
venue kinds (blocked, lunch, soft, info) and the grid-restart fields of a blocked period.
"""

from django.db import migrations, models

KINDS = [
    "interview",
    "technical_challenge",
    "presentation",
    "recap",
    "award",
    "ceremony",
    "briefing",
    "other",
    "blocked",
    "lunch",
    "soft",
    "info",
]


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0045_eventblock_leagues"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="teamevent",
            name="core_teamevent_kind_valid",
        ),
        migrations.AddField(
            model_name="teamevent",
            name="custom_start",
            field=models.DateTimeField(
                blank=True,
                help_text="Where the grid restarts. Only with a custom restart.",
                null=True,
            ),
        ),
        migrations.AddField(
            model_name="teamevent",
            name="disciplines",
            field=models.CharField(
                blank=True,
                default="",
                help_text="Comma-separated Discipline values: every team of the leagues of these disciplines.",
                max_length=40,
            ),
        ),
        migrations.AddField(
            model_name="teamevent",
            name="grid_after",
            field=models.CharField(
                blank=True,
                choices=[
                    ("restart", "Restart the grid at the end of the block"),
                    ("keep", "Keep the day's rhythm"),
                    ("custom", "Restart the grid at a time I choose"),
                ],
                default="",
                help_text="Blocked periods only: where the slot grid continues once the block ends.",
                max_length=10,
            ),
        ),
        migrations.AddField(
            model_name="teamevent",
            name="info_only",
            field=models.BooleanField(
                default=False,
                help_text="Info only: the event never warns and auto-place ignores it.",
            ),
        ),
        migrations.AlterField(
            model_name="teamevent",
            name="kind",
            field=models.CharField(
                choices=[
                    ("interview", "Interview"),
                    ("technical_challenge", "Technical challenge"),
                    ("presentation", "Presentation"),
                    ("recap", "Recap"),
                    ("award", "Award ceremony"),
                    ("ceremony", "Ceremony"),
                    ("briefing", "Briefing"),
                    ("other", "Other"),
                    ("blocked", "Blocked period (nothing is placed)"),
                    ("lunch", "Lunch (soft window)"),
                    ("soft", "Soft block (avoided, may be used with a warning)"),
                    ("info", "Note (no effect)"),
                ],
                default="interview",
                max_length=20,
            ),
        ),
        migrations.AlterField(
            model_name="teamevent",
            name="teams",
            field=models.ManyToManyField(
                blank=True,
                help_text="One team, or a group of teams, besides the scope above.",
                related_name="team_events",
                to="core.team",
            ),
        ),
        migrations.AddConstraint(
            model_name="teamevent",
            constraint=models.CheckConstraint(
                condition=models.Q(("kind__in", KINDS)), name="core_teamevent_kind_valid"
            ),
        ),
        migrations.AddConstraint(
            model_name="teamevent",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("grid_after__in", ["restart", "keep", "custom"]), ("kind", "blocked")),
                    models.Q(models.Q(("kind", "blocked"), _negated=True), ("grid_after", "")),
                    _connector="OR",
                ),
                name="core_teamevent_grid_after_only_when_blocked",
            ),
        ),
        migrations.AddConstraint(
            model_name="teamevent",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("custom_start__gte", models.F("ends_at")),
                        ("custom_start__isnull", False),
                        ("grid_after", "custom"),
                    ),
                    models.Q(
                        ("custom_start__isnull", True),
                        models.Q(("grid_after", "custom"), _negated=True),
                    ),
                    _connector="OR",
                ),
                name="core_teamevent_custom_start_when_custom",
            ),
        ),
    ]
