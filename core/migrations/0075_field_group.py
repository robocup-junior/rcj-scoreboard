"""Locations get a group. An existing field linked only to rescue leagues becomes a rescue
field, one linked only to OnStage leagues an "other" location; every other field stays soccer.
The digit rule on names moves to ``Field.clean`` (soccer only)."""

from collections import defaultdict

from django.db import migrations, models

from core.activity.migration_audit import summary

#: League type -> location group (``Field.LEAGUE_GROUPS``).
GROUPS = {"soccer": "soccer", "rescue": "rescue", "onstage": "other"}


def set_groups(apps, schema_editor):
    Field = apps.get_model("core", "Field")
    moved = defaultdict(list)
    for field in Field.objects.prefetch_related("leagues").order_by("pk"):
        groups = {GROUPS[lg.league_type] for lg in field.leagues.all()}
        # A field with no soccer league never was used by soccer: rescue wins over OnStage.
        if groups and "soccer" not in groups:
            field.group = "rescue" if "rescue" in groups else "other"
            field.save(update_fields=["group"])
            moved[field.tournament_id].append(f"{field.name}: {field.group}")
    for tournament_id, lines in moved.items():
        summary(
            apps,
            tournament_id=tournament_id,
            changes={"location kind": ["soccer", "; ".join(lines)]},
            note="Fields used only by rescue or OnStage leagues became locations of that kind.",
            migration="core.0075_field_group",
        )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0074_system_mail_template_drop_surveys"),
    ]

    operations = [
        migrations.AddField(
            model_name="field",
            name="group",
            field=models.CharField(
                choices=[
                    ("soccer", "Soccer fields"),
                    ("rescue", "Rescue fields"),
                    ("room", "Rooms"),
                    ("other", "Other locations"),
                ],
                default="soccer",
                max_length=10,
            ),
        ),
        migrations.AlterField(
            model_name="field",
            name="name",
            field=models.CharField(max_length=120),
        ),
        migrations.AlterField(
            model_name="field",
            name="short_name",
            field=models.CharField(max_length=20),
        ),
        migrations.RunPython(set_groups, migrations.RunPython.noop),
    ]
