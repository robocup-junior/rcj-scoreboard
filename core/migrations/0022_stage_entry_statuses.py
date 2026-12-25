from django.db import migrations, models

from core.activity.migration_audit import summary


def withdraw_out_of_play_entries(apps, schema_editor):
    """No page set "advanced" or "eliminated", only a site administrator could. Such a team
    played no further match of the stage, which "withdrawn" says; a host can re-activate it."""
    StageEntry = apps.get_model("core", "StageEntry")
    by_tournament = {}
    for entry in (
        StageEntry.objects.filter(status__in=["advanced", "eliminated"])
        .select_related("stage__league", "team")
        .order_by("pk")
    ):
        by_tournament.setdefault(entry.stage.league.tournament_id, []).append(entry)
    for tournament_id, entries in by_tournament.items():
        changes = {
            f"{entry.team.name} in {entry.stage.name}": [entry.status, "withdrawn"]
            for entry in entries
        }
        StageEntry.objects.filter(pk__in=[entry.pk for entry in entries]).update(status="withdrawn")
        summary(
            apps,
            tournament_id=tournament_id,
            changes=changes,
            note="A team in a stage is now either active or withdrawn.",
            migration="core.0022_stage_entry_statuses",
        )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0021_drop_artwork_blobs"),
    ]

    operations = [
        migrations.RunPython(withdraw_out_of_play_entries, migrations.RunPython.noop),
        migrations.RemoveConstraint(model_name="stageentry", name="core_stageentry_status_valid"),
        migrations.AlterField(
            model_name="stageentry",
            name="status",
            field=models.CharField(
                choices=[("active", "Active"), ("withdrawn", "Withdrawn")],
                default="active",
                max_length=12,
            ),
        ),
        migrations.AddConstraint(
            model_name="stageentry",
            constraint=models.CheckConstraint(
                condition=models.Q(("status__in", ["active", "withdrawn"])),
                name="core_stageentry_status_valid",
            ),
        ),
    ]
