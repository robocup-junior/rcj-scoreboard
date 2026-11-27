"""The built-in field types (#553 round 3): Soccer 1v1, Soccer 2v2, Line and Maze are built in by
their codes (``core.fields.types.BUILT_IN``): never renamed or deleted. Each tournament gets any
missing one, and each carries its built-in name and group again. A row of the tournament's own
that already uses a built-in code with the other group (a soccer ``line``) gets a new code first,
and its fields and leagues follow; a type of its own that already uses a built-in name gets
" (own)" added. "Other" is built in too but has no row (the soccer catch-all code), so there is
nothing to write for it. One audit summary entry per tournament that changed
(``core.activity.migration_audit``).

Reverse does nothing: the names and rows written here are valid before this migration as well
(they were the seeded ones), and the earlier state (a renamed or deleted built-in) cannot be told
apart from a later change.
"""

from django.db import migrations

BUILT_IN = (
    ("1v1", "Soccer 1v1", "soccer", 0),
    ("2v2", "Soccer 2v2", "soccer", 10),
    ("line", "Line", "rescue", 20),
    ("maze", "Maze", "rescue", 30),
)


def forward(apps, schema_editor):
    from core.activity import migration_audit

    Tournament = apps.get_model("core", "Tournament")
    FieldType = apps.get_model("core", "FieldType")
    Field = apps.get_model("core", "Field")
    League = apps.get_model("core", "League")
    for tournament_id in Tournament.objects.values_list("pk", flat=True).iterator():
        types = FieldType.objects.filter(tournament_id=tournament_id)
        notes = []
        for code, name, group, order in BUILT_IN:
            row = types.filter(code=code).first()
            if row is not None and row.group != group:
                taken = set(types.values_list("code", flat=True))
                new, n = f"{code}-own", 1
                while new in taken:
                    n += 1
                    new = f"{code}-own-{n}"
                Field.objects.filter(tournament_id=tournament_id, table_type=code).update(
                    table_type=new
                )
                League.objects.filter(tournament_id=tournament_id, table_type=code).update(
                    table_type=new
                )
                types.filter(pk=row.pk).update(code=new)
                notes.append(f"{row.name} recoded {code} -> {new}")
                row = None
            for other in types.exclude(code=code).filter(name__iexact=name):
                types.filter(pk=other.pk).update(name=f"{other.name} (own)")
                notes.append(f"{other.name} renamed {other.name} (own)")
            if row is None:
                FieldType.objects.create(
                    tournament_id=tournament_id, code=code, name=name, group=group, order=order
                )
                notes.append(f"{name} added")
            elif row.name != name:
                types.filter(pk=row.pk).update(name=name)
                notes.append(f"{row.name} renamed {name}")
        if notes:
            note = "built-in field types: " + "; ".join(notes)
            migration_audit.summary(
                apps,
                tournament_id=tournament_id,
                changes={"field_types": ["", note]},
                note=note,
                migration="core.0082_builtin_field_types",
            )


class Migration(migrations.Migration):
    dependencies = [("core", "0081_table_type_label")]

    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
