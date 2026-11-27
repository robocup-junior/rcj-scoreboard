"""Field types get a group (soccer or rescue fields, #553 round 2).

Existing types keep their codes, so leagues, soccer fields and the scheduler's 1v1/2v2 rules are
unchanged; the seeded 1v1 and 2v2 still carrying their seeded name are named Soccer 1v1 and
Soccer 2v2 (unless another type already has that name). A type only rescue fields use, and an
unused type coded ``line`` or ``maze``, becomes a rescue type; its fields keep it. Each tournament
then has the rescue types Line and Maze: an existing rescue type of that name is reused, and a
``line``/``maze`` code soccer still uses gives the new rescue row another code. A rescue field
with no rescue type takes Maze when most Line/Maze runs on it are maze runs, else Line. Rooms and
other locations lose their type ("Other" before). A tournament with no type rows gets all four
built-ins. One audit summary entry per tournament (``core.activity.migration_audit``). The schema change
comes first; the data writes come last, so no ALTER TABLE follows pending trigger events on
PostgreSQL.
"""

from collections import Counter

from django.db import migrations, models

RENAMES = {"1v1": ("1v1", "Soccer 1v1"), "2v2": ("2v2", "Soccer 2v2")}
SEED = (("1v1", "Soccer 1v1", "soccer", 0), ("2v2", "Soccer 2v2", "soccer", 10))
RESCUE_SEED = (("line", "Line", 20), ("maze", "Maze", 30))
#: Names of the rescue rows this migration creates; ``backward`` deletes the rescue rows of these
#: names (an organizer's own rescue Line or Maze too: reversing is lossy there).
RESCUE_NAMES = {"Line", "Maze", "Line (rescue)", "Maze (rescue)"}
SHARED_GROUPS = ("room", "other")


def _rescue_type(FieldType, tournament_id, code, name, order, soccer_used) -> tuple[str, bool]:
    """The code of the tournament's rescue type ``name`` (Line or Maze), creating it when there is
    none; returns ``(code, created)``."""
    rows = list(FieldType.objects.filter(tournament_id=tournament_id))
    same_name = [r for r in rows if r.group == "rescue" and r.name.casefold() == name.casefold()]
    if same_name:
        return same_name[0].code, False
    by_code = {r.code: r for r in rows}
    row = by_code.get(code)
    if row is not None and row.group == "rescue":
        return code, False
    if row is not None and code not in soccer_used:
        row.group = "rescue"
        row.save(update_fields=["group"])
        return code, False
    new_code, n = code, 1
    while new_code in by_code:
        n += 1
        new_code = f"{code}-{n}"
    taken_names = {r.name.casefold() for r in rows}
    new_name = name if name.casefold() not in taken_names else f"{name} (rescue)"
    FieldType.objects.create(
        tournament_id=tournament_id, code=new_code, name=new_name, group="rescue", order=order
    )
    return new_code, True


def forward(apps, schema_editor):
    from core.activity import migration_audit

    Tournament = apps.get_model("core", "Tournament")
    FieldType = apps.get_model("core", "FieldType")
    Field = apps.get_model("core", "Field")
    League = apps.get_model("core", "League")
    RescueRun = apps.get_model("rescue", "RescueRun")
    for tournament_id in Tournament.objects.values_list("pk", flat=True):
        notes = []
        types = FieldType.objects.filter(tournament_id=tournament_id)
        if not types.exists():
            for code, name, group, order in SEED:
                FieldType.objects.create(
                    tournament_id=tournament_id, code=code, name=name, group=group, order=order
                )
            notes.append("soccer field types added (Soccer 1v1, Soccer 2v2)")
        names = {n.casefold() for n in types.values_list("name", flat=True)}
        for code, (old, new) in RENAMES.items():
            if new.casefold() in names:
                continue
            if types.filter(code=code, name=old).update(name=new):
                notes.append(f"{old} renamed {new}")
        fields = Field.objects.filter(tournament_id=tournament_id)
        soccer_used = set(fields.filter(group="soccer").values_list("table_type", flat=True)) | set(
            League.objects.filter(tournament_id=tournament_id).values_list("table_type", flat=True)
        )
        rescue_used = set(fields.filter(group="rescue").values_list("table_type", flat=True))
        regrouped = []
        for row in types.exclude(code__in=RENAMES):
            only_rescue = row.code in rescue_used and row.code not in soccer_used
            free_seed = row.code in ("line", "maze") and row.code not in soccer_used
            if only_rescue or free_seed:
                row.group = "rescue"
                row.save(update_fields=["group"])
                regrouped.append(row.name)
        if regrouped:
            notes.append(f"rescue field types now ({', '.join(regrouped)})")
        codes, added = {}, []
        for code, name, order in RESCUE_SEED:
            codes[code], created = _rescue_type(
                FieldType, tournament_id, code, name, order, soccer_used
            )
            if created:
                added.append(name)
        if added:
            notes.append(f"rescue field types added ({', '.join(added)})")
        rescue_codes = set(types.filter(group="rescue").values_list("code", flat=True))
        typed = Counter()
        for field in fields.filter(group="rescue").exclude(table_type__in=rescue_codes):
            kinds = Counter(
                RescueRun.objects.filter(
                    field_id=field.pk, stage__stage_type__in=("line", "maze")
                ).values_list("stage__stage_type", flat=True)
            )
            code = codes["maze"] if kinds["maze"] > kinds["line"] else codes["line"]
            Field.objects.filter(pk=field.pk).update(table_type=code)
            typed[code] += 1
        if typed:
            notes.append(
                "rescue fields typed ("
                + ", ".join(f"{n} {code}" for code, n in sorted(typed.items()))
                + ")"
            )
        cleared = (
            fields.filter(group__in=SHARED_GROUPS).exclude(table_type="").update(table_type="")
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
    """Drops the rescue rows named in ``RESCUE_NAMES`` and gives rooms and the rescue fields left
    without a type "Other" again; other types moved to rescue stay (the group column goes)."""
    FieldType = apps.get_model("core", "FieldType")
    Field = apps.get_model("core", "Field")
    FieldType.objects.filter(group="rescue", name__in=RESCUE_NAMES).delete()
    for code, (old, new) in RENAMES.items():
        FieldType.objects.filter(code=code, name=new).update(name=old)
    Field.objects.filter(group__in=SHARED_GROUPS).update(table_type="other")
    for field in Field.objects.filter(group="rescue"):
        if not FieldType.objects.filter(
            tournament_id=field.tournament_id, code=field.table_type
        ).exists():
            Field.objects.filter(pk=field.pk).update(table_type="other")


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0079_drop_classic_calendar_filters"),
        ("rescue", "0022_run_version"),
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
