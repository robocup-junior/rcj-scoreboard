"""A location keeps only the league links of its own group: 0075 left a mixed field's links to
leagues of another group (they could never use it)."""

from collections import defaultdict

from django.db import migrations

from core.activity.migration_audit import summary

#: League type -> location group (``Field.LEAGUE_GROUPS``).
GROUPS = {"soccer": "soccer", "rescue": "rescue", "onstage": "other"}


def drop_foreign_links(apps, schema_editor):
    Field = apps.get_model("core", "Field")
    dropped = defaultdict(list)
    for field in Field.objects.prefetch_related("leagues").order_by("pk"):
        foreign = [lg for lg in field.leagues.all() if GROUPS[lg.league_type] != field.group]
        if foreign:
            field.leagues.remove(*foreign)
            names = ", ".join(sorted(lg.abbrev for lg in foreign))
            dropped[field.tournament_id].append(f"{field.name}: {names}")
    for tournament_id, lines in dropped.items():
        summary(
            apps,
            tournament_id=tournament_id,
            changes={"location leagues of another kind": ["; ".join(lines), ""]},
            note="A location keeps only the leagues of its own kind (they could never use it).",
            migration="core.0076_field_leagues_in_group",
        )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0075_field_group"),
    ]

    operations = [
        migrations.RunPython(drop_foreign_links, migrations.RunPython.noop),
    ]
