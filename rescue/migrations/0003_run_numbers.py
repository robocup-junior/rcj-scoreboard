import django.db.models.deletion
from django.db import migrations, models

from core.activity.migration_audit import summary


def number_existing_runs(apps, schema_editor):
    """Number and code the runs that exist already, as ``RescueRun.assign_references`` would:
    numbers after the highest one the tournament has handed out, codes per stage, skipping a
    code another run or match of the tournament holds, both in creation order."""
    RescueRun = apps.get_model("rescue", "RescueRun")
    RescueRunCounter = apps.get_model("rescue", "RescueRunCounter")
    Match = apps.get_model("soccer", "Match")
    ScheduleTemplate = apps.get_model("soccer", "ScheduleTemplate")

    runs = list(
        RescueRun.objects.filter(number__isnull=True)
        .select_related("stage__league")
        .order_by("id")
    )
    tops = {}
    firsts = {}
    taken = {}
    counters = {}
    for run in runs:
        tournament_id = run.stage.league.tournament_id
        if tournament_id not in tops:
            top = 0
            for value in (
                ScheduleTemplate.objects.filter(tournament_id=tournament_id)
                .aggregate(top=models.Max("last_match_number"))["top"],
                Match.objects.filter(stage__league__tournament_id=tournament_id)
                .aggregate(top=models.Max("number"))["top"],
            ):
                top = max(top, value or 0)
            tops[tournament_id] = top
            firsts[tournament_id] = top + 1
            taken[tournament_id] = set(
                Match.objects.filter(stage__league__tournament_id=tournament_id)
                .exclude(code="")
                .values_list("code", flat=True)
            )
        tops[tournament_id] += 1
        counter = counters.get(run.stage_id)
        if counter is None:
            counter, _ = RescueRunCounter.objects.get_or_create(stage_id=run.stage_id)
            counters[run.stage_id] = counter
        code = None
        while code is None or code in taken[tournament_id]:
            counter.last_sequence += 1
            code = f"{run.stage.league.abbrev}#{run.stage.order}:{counter.last_sequence:02d}"
        taken[tournament_id].add(code)
        run.tournament_id = tournament_id
        run.number = tops[tournament_id]
        run.code = code
    RescueRun.objects.bulk_update(runs, ["tournament", "number", "code"])
    for counter in counters.values():
        counter.save(update_fields=["last_sequence"])
    for tournament_id, top in tops.items():
        template, _ = ScheduleTemplate.objects.get_or_create(tournament_id=tournament_id)
        if template.last_match_number < top:
            template.last_match_number = top
            template.save(update_fields=["last_match_number"])
        summary(
            apps,
            tournament_id=tournament_id,
            changes={"rescue run numbers": [None, f"{firsts[tournament_id]}-{top}"]},
            note="Numbered and coded the existing rescue runs, in creation order.",
            migration="rescue.0003_run_numbers",
        )


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0003_system_mail_templates_and_log_indexes"),
        ("rescue", "0002_map_builder_tiles_element_types_layouts"),
        ("soccer", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="RescueRunCounter",
            fields=[
                ("stage", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, primary_key=True, serialize=False, to="core.stage")),
                ("last_sequence", models.PositiveIntegerField(default=0)),
            ],
        ),
        migrations.AddField(
            model_name="rescuerun",
            name="number",
            field=models.PositiveIntegerField(null=True, editable=False),
        ),
        migrations.AddField(
            model_name="rescuerun",
            name="code",
            field=models.CharField(null=True, editable=False, max_length=40),
        ),
        migrations.AddField(
            model_name="rescuerun",
            name="tournament",
            field=models.ForeignKey(db_index=False, editable=False, null=True, on_delete=django.db.models.deletion.CASCADE, related_name="+", to="core.tournament"),
        ),
        migrations.RunPython(number_existing_runs, migrations.RunPython.noop, elidable=False),
        migrations.AlterField(
            model_name="rescuerun",
            name="number",
            field=models.PositiveIntegerField(blank=True, db_index=True, editable=False),
        ),
        migrations.AlterField(
            model_name="rescuerun",
            name="code",
            field=models.CharField(blank=True, db_index=True, editable=False, max_length=40),
        ),
        migrations.AlterField(
            model_name="rescuerun",
            name="tournament",
            field=models.ForeignKey(db_index=False, editable=False, on_delete=django.db.models.deletion.CASCADE, related_name="+", to="core.tournament"),
        ),
        migrations.AddConstraint(
            model_name="rescuerun",
            constraint=models.UniqueConstraint(fields=("tournament", "code"), name="rescue_run_tournament_code_uniq"),
        ),
        migrations.AddConstraint(
            model_name="rescuerun",
            constraint=models.UniqueConstraint(fields=("tournament", "number"), name="rescue_run_tournament_number_uniq"),
        ),
    ]
