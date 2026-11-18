"""Locations get a group. An existing field linked only to rescue leagues becomes a rescue
field, one linked only to OnStage leagues an "other" location; every other field stays soccer.
The digit rule on names moves to ``Field.clean`` (soccer only)."""

from django.db import migrations, models

#: League type -> location group (``Field.LEAGUE_GROUPS``).
GROUPS = {"soccer": "soccer", "rescue": "rescue", "onstage": "other"}


def set_groups(apps, schema_editor):
    Field = apps.get_model("core", "Field")
    for field in Field.objects.prefetch_related("leagues"):
        groups = {GROUPS[lg.league_type] for lg in field.leagues.all()}
        if len(groups) == 1 and groups != {"soccer"}:
            field.group = groups.pop()
            field.save(update_fields=["group"])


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
