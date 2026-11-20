"""Rescue fields become locations: each ``RescueField`` turns into a ``core.Field`` in the
rescue group and its runs follow it. Every row is kept.

The reverse turns every rescue location (made here, regrouped by core 0075, or added later, with
or without leagues and runs) back into a ``RescueField`` and moves its runs there, then deletes
the location: left behind it would be a field soccer may use. A location with leagues that a
calendar item or match still uses is kept as a field too (before core 0075 such a field was
linked to its rescue leagues only) and named in the audit."""

import re
from collections import defaultdict

import django.db.models.deletion
from django.db import migrations, models

from core.migration_audit import summary

SHORT = 20
OLD_NAME = 80  # RescueField.name
MARK = " (Rescue)"


def _free(name, taken, limit):
    """``name`` cut to ``limit``, numbered (" 2", " 3", ...) until it is not in ``taken``."""
    value, n = name[:limit], 1
    while value in taken:
        n += 1
        suffix = f" {n}"
        value = name[: limit - len(suffix)] + suffix
    return value


def _flush_constraints(schema_editor):
    """Check the deferred foreign keys of the rows written above now: PostgreSQL refuses the
    ALTER TABLE that follows in this migration while trigger events are pending."""
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("SET CONSTRAINTS ALL IMMEDIATE")


def forward(apps, schema_editor):
    RescueField = apps.get_model("rescue", "RescueField")
    RescueRun = apps.get_model("rescue", "RescueRun")
    Field = apps.get_model("core", "Field")
    made = defaultdict(list)
    for old in RescueField.objects.order_by("tournament_id", "name", "pk"):
        existing = Field.objects.filter(tournament_id=old.tournament_id)
        names = set(existing.values_list("name", flat=True))
        shorts = set(existing.values_list("short_name", flat=True))
        # A soccer field may already carry the name: keep both, mark the rescue one.
        name = old.name if old.name not in names else _free(f"{old.name}{MARK}", names, 120)
        location = Field.objects.create(
            tournament_id=old.tournament_id,
            group="rescue",
            name=name,
            short_name=_free(old.name, shorts, SHORT),
        )
        RescueRun.objects.filter(field_id=old.pk).update(location=location)
        made[old.tournament_id].append(location.name)
    for tournament_id, names in made.items():
        summary(
            apps,
            tournament_id=tournament_id,
            changes={"rescue fields": ["", ", ".join(names)]},
            note="Rescue fields became locations in the one location list; runs follow them.",
            migration="rescue.0019_rescue_fields_become_locations",
        )
    _flush_constraints(schema_editor)


def _in_use(location) -> bool:
    """Whether a calendar item holds the location or a match or run points at it; links that
    cascade (soccer availability) do not count."""
    for rel in location._meta.related_objects:
        if rel.one_to_many and rel.on_delete is models.CASCADE:
            continue
        if rel.related_model._base_manager.filter(**{rel.field.name: location}).exists():
            return True
    return False


def backward(apps, schema_editor):
    RescueField = apps.get_model("rescue", "RescueField")
    RescueRun = apps.get_model("rescue", "RescueRun")
    Field = apps.get_model("core", "Field")
    marked = re.compile(rf"{re.escape(MARK)}(?: \d+)?$")
    moved, kept = defaultdict(list), defaultdict(list)
    for location in Field.objects.filter(group="rescue").order_by("pk"):
        taken = set(
            RescueField.objects.filter(tournament_id=location.tournament_id).values_list(
                "name", flat=True
            )
        )
        old = RescueField.objects.create(
            tournament_id=location.tournament_id,
            name=_free(marked.sub("", location.name), taken, OLD_NAME),
        )
        RescueRun.objects.filter(location_id=location.pk).update(field=old, location=None)
        moved[location.tournament_id].append(old.name)
        if location.leagues.exists() and _in_use(location):
            kept[location.tournament_id].append(location.name)
        else:
            location.delete()
    for tournament_id in moved:
        changes = {"rescue fields": [", ".join(moved[tournament_id]), ""]}
        if kept[tournament_id]:
            changes["rescue fields also kept as fields (in use)"] = [
                "",
                ", ".join(kept[tournament_id]),
            ]
        summary(
            apps,
            tournament_id=tournament_id,
            changes=changes,
            note="Rescue locations went back to the rescue field list; runs follow them.",
            migration="rescue.0019_rescue_fields_become_locations",
        )
    _flush_constraints(schema_editor)


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0075_field_group"),
        ("rescue", "0018_ranking_run_counting"),
    ]

    operations = [
        migrations.AlterField(
            model_name="rescuerun",
            name="field",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="runs",
                to="rescue.rescuefield",
            ),
        ),
        migrations.AddField(
            model_name="rescuerun",
            name="location",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="rescue_runs",
                to="core.field",
            ),
        ),
        migrations.RunPython(forward, backward),
        migrations.RemoveField(model_name="rescuerun", name="field"),
        migrations.RenameField(model_name="rescuerun", old_name="location", new_name="field"),
        migrations.AlterField(
            model_name="rescuerun",
            name="field",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="rescue_runs",
                to="core.field",
            ),
        ),
        migrations.DeleteModel(name="RescueField"),
    ]
