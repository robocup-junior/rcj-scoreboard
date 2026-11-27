"""Field types become editable rows (LF-01, TP-10, TP-11).

Every tournament gets the types 1v1 and 2v2 (one audit summary entry per tournament, through
``core.activity.migration_audit``). ``League.table_type`` and ``Field.table_type`` keep holding the type's
code, so no row changes; they lose their fixed choice list and widen to fit a code an
organizer's type name produces. The standard league list stays in the code (TP-10)."""

import django.db.models.deletion
from django.db import migrations, models

_SEED = (("1v1", "1v1"), ("2v2", "2v2"))


def seed_types(apps, schema_editor):
    from core.activity import migration_audit

    Tournament = apps.get_model("core", "Tournament")
    FieldType = apps.get_model("core", "FieldType")
    for tournament_id in Tournament.objects.values_list("pk", flat=True):
        FieldType.objects.bulk_create(
            [
                FieldType(tournament_id=tournament_id, code=code, name=name, order=i * 10)
                for i, (code, name) in enumerate(_SEED)
            ],
            ignore_conflicts=True,
        )
        migration_audit.summary(
            apps,
            tournament_id=tournament_id,
            changes={"field_types": ["", "2 field types added (1v1, 2v2)"]},
            note="2 field types added (1v1, 2v2)",
            migration="core.0056_fieldtype",
        )


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0055_tournament_setup_wizard"),
        ("auditlog", "0017_add_actor_email"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        migrations.CreateModel(
            name="FieldType",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("code", models.SlugField(max_length=20)),
                ("name", models.CharField(max_length=60)),
                ("order", models.PositiveSmallIntegerField(default=0)),
                (
                    "tournament",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="field_types",
                        to="core.tournament",
                    ),
                ),
            ],
            options={"ordering": ["order", "id"]},
        ),
        migrations.AddConstraint(
            model_name="fieldtype",
            constraint=models.UniqueConstraint(fields=("tournament", "code"), name="core_fieldtype_tourn_code"),
        ),
        migrations.AlterField(
            model_name="league",
            name="table_type",
            field=models.CharField(
                blank=True,
                help_text="The kind of table this league plays on. New tables of that type start with this league ticked.",
                max_length=20,
            ),
        ),
        migrations.AlterField(
            model_name="field",
            name="table_type",
            field=models.CharField(
                default="other",
                help_text="The code of one of the tournament's field types; Other for anything else.",
                max_length=20,
            ),
        ),
        migrations.RunPython(seed_types, migrations.RunPython.noop),
    ]
