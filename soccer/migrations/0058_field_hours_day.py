"""FieldHoursDay (P-C7): "this table's hours on this day are decided".

Until now a table with no windows on a day was closed that day. The live default (the leagues'
hours) now covers every day nobody decided, so the data step keeps today's behaviour: every
tournament day of a table that has windows on some day is marked decided, and its empty days
stay closed. Tables with no windows at all follow the default. One summary entry per tournament.
"""

import datetime

import django.db.models.deletion
from django.db import migrations, models

from core.activity import migration_audit


def mark_decided_days(apps, schema_editor):
    Field = apps.get_model("core", "Field")
    Availability = apps.get_model("soccer", "FieldAvailability")
    Mark = apps.get_model("soccer", "FieldHoursDay")
    with_rows = set(Availability.objects.values_list("field_id", flat=True))
    marks = []
    per_tournament: dict[int, list[int]] = {}
    for field in Field.objects.filter(pk__in=with_rows).select_related("tournament"):
        t = field.tournament
        n = (t.end_date - t.start_date).days + 1
        days = [t.start_date + datetime.timedelta(days=i) for i in range(max(n, 0))]
        # Days outside the tournament that hold windows stay decided through their rows.
        marks += [Mark(field=field, date=day) for day in days]
        per_tournament.setdefault(t.pk, []).append(field.pk)
    Mark.objects.bulk_create(marks)
    for tournament_id, field_ids in per_tournament.items():
        migration_audit.summary(
            apps,
            tournament_id=tournament_id,
            changes={
                "Table hours": [
                    "empty days closed",
                    f"{len(field_ids)} table(s): every day marked decided (empty days stay closed)",
                ]
            },
            note=(
                "Playing hours now follow the leagues' hours on days nobody decided; tables that "
                "already had hours keep every day as it was."
            ),
            migration="soccer.0058_field_hours_day",
        )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0055_tournament_setup_wizard"),
        ("soccer", "0057_takes_left_out"),
    ]

    operations = [
        migrations.CreateModel(
            name="FieldHoursDay",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("date", models.DateField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "field",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="hours_days",
                        to="core.field",
                    ),
                ),
            ],
            options={
                "ordering": ["field", "date"],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("field", "date"), name="soccer_fieldhoursday_uniq"
                    )
                ],
            },
        ),
        migrations.RunPython(mark_decided_days, migrations.RunPython.noop),
    ]
