"""Field types get a group (soccer or rescue fields, #553 round 2).

Every existing type is a soccer type and keeps its code, so leagues, soccer fields and the
scheduler's 1v1/2v2 rules are unchanged; the seeded 1v1 and 2v2 still carrying their seeded name
are named Soccer 1v1 and Soccer 2v2. Each tournament gets the rescue types Line and Maze; a rescue
field takes Maze when most Line/Maze runs on it are maze runs, else Line. Rooms and other
locations lose their type ("Other" before). One audit summary entry per tournament
(``core.migration_audit``). The schema change comes first; the data writes come last, so no
ALTER TABLE follows pending trigger events on PostgreSQL.
"""

from collections import Counter

from django.db import migrations, models

RENAMES = {"1v1": ("1v1", "Soccer 1v1"), "2v2": ("2v2", "Soccer 2v2")}
RESCUE_SEED = (("line", "Line", 20), ("maze", "Maze", 30))
SHARED_GROUPS = ("room", "other")


def forward(apps, schema_editor):
    from core import migration_audit

    Tournament = apps.get_model("core", "Tournament")
    FieldType = apps.get_model("core", "FieldType")
    Field = apps.get_model("core", "Field")
    RescueRun = apps.get_model("rescue", "RescueRun")
    for tournament_id in Tournament.objects.values_list("pk", flat=True):
        notes = []
        for code, (old, new) in RENAMES.items():
            if FieldType.objects.filter(tournament_id=tournament_id, code=code, name=old).update(
                name=new
            ):
                notes.append(f"{old} renamed {new}")
        added = []
        for code, name, order in RESCUE_SEED:
            _row, created = FieldType.objects.get_or_create(
                tournament_id=tournament_id,
                code=code,
                defaults={"name": name, "group": "rescue", "order": order},
            )
            if created:
                added.append(name)
        if added:
            notes.append(f"rescue field types added ({', '.join(added)})")
        typed = Counter()
        for field in Field.objects.filter(tournament_id=tournament_id, group="rescue"):
            kinds = Counter(
                RescueRun.objects.filter(
                    field_id=field.pk, stage__stage_type__in=("line", "maze")
                ).values_list("stage__stage_type", flat=True)
            )
            code = "maze" if kinds["maze"] > kinds["line"] else "line"
            Field.objects.filter(pk=field.pk).update(table_type=code)
            typed[code] += 1
        if typed:
            notes.append(
                "rescue fields typed ("
                + ", ".join(f"{n} {code}" for code, n in sorted(typed.items()))
                + ")"
            )
        cleared = (
            Field.objects.filter(tournament_id=tournament_id, group__in=SHARED_GROUPS)
            .exclude(table_type="")
            .update(table_type="")
        )
        if cleared:
            notes.append(f"{cleared} rooms and other locations without a field type")
        if notes:
            note = "; ".join(notes)
            migration_audit.summary(
                apps,
                tournament_id=tournament_id,
                changes={"field_types": ["", note]},
                note=note,
                migration="core.0080_fieldtype_group",
            )


def backward(apps, schema_editor):
    FieldType = apps.get_model("core", "FieldType")
    Field = apps.get_model("core", "Field")
    Field.objects.filter(group__in=("rescue", *SHARED_GROUPS)).update(table_type="other")
    FieldType.objects.filter(group="rescue").delete()
    for code, (old, new) in RENAMES.items():
        FieldType.objects.filter(code=code, name=new).update(name=old)


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0079_drop_classic_calendar_filters"),
        ("rescue", "0021_run_version"),
        ("auditlog", "0017_add_actor_email"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        migrations.AddField(
            model_name="fieldtype",
            name="group",
            field=models.CharField(
                choices=[("soccer", "Soccer"), ("rescue", "Rescue")],
                default="soccer",
                max_length=10,
            ),
        ),
        migrations.AlterField(
            model_name="field",
            name="table_type",
            field=models.CharField(
                blank=True,
                default="other",
                help_text=(
                    "The code of one of the tournament's field types of the field's group (Other "
                    "for any other soccer field); empty for rooms and other locations."
                ),
                max_length=20,
            ),
        ),
        migrations.RunPython(forward, backward),
    ]
