"""Append existing Rescue runs to each tournament's soccer sequence."""

from django.db import migrations, models

from core.activity.migration_audit import summary


def number_runs(apps, schema_editor):
    Run = apps.get_model("rescue", "RescueRun")
    Match = apps.get_model("soccer", "Match")
    Template = apps.get_model("soccer", "ScheduleTemplate")

    tournaments = Run.objects.order_by().values_list("stage__league__tournament_id", flat=True)
    for tournament_id in tournaments.distinct():
        template, _ = Template.objects.get_or_create(tournament_id=tournament_id)
        matches = Match.objects.filter(stage__league__tournament_id=tournament_id)
        highest = matches.aggregate(top=models.Max("number"))["top"] or 0
        first = max(highest, template.last_match_number) + 1
        runs = list(
            Run.objects.filter(stage__league__tournament_id=tournament_id).only("id").order_by("pk")
        )
        for number, run in enumerate(runs, first):
            run.number = number
        Run.objects.bulk_update(runs, ["number"], batch_size=500)
        template.last_match_number = runs[-1].number
        template.save(update_fields=["last_match_number"])
        summary(
            apps,
            tournament_id=tournament_id,
            changes={"numbered_rescue_runs": [0, len(runs)]},
            note=f"Assigned numbers {first} to {template.last_match_number} to existing Rescue runs.",
            migration="rescue.0002_run_numbers",
        )


class Migration(migrations.Migration):
    dependencies = [
        ("rescue", "0001_initial"),
        ("soccer", "0001_initial"),
        ("auditlog", "0017_add_actor_email"),
    ]

    operations = [
        migrations.AddField(
            model_name="rescuerun",
            name="number",
            field=models.PositiveIntegerField(null=True),
        ),
        # Keep the counter high on rollback so printed run numbers cannot be reused.
        migrations.RunPython(number_runs, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="rescuerun",
            name="number",
            field=models.PositiveIntegerField(editable=False, blank=True, db_index=True),
        ),
    ]
