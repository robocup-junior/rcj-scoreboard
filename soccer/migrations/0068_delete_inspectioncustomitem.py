"""Retire the old host-added inspection items (NB-57).

``0063`` copied every custom item into its league's checklist as an ordinary item (key
``custom_<n>``); nothing reads the table any more. The table is dropped only if it is empty:
a leftover row stops the update with a message naming it, and nothing is deleted. The check
looks at the table only. Reversing recreates the empty table.
"""

from django.db import migrations

LISTED = 20


def refuse_if_any_custom_item(apps, schema_editor):
    Item = apps.get_model("soccer", "InspectionCustomItem")
    rows = Item.objects.using(schema_editor.connection.alias).select_related(
        "tournament", "league"
    )
    total = rows.count()
    if not total:
        return
    lines = [
        f"- tournament {item.tournament.name!r}, "
        f"league {item.league.name if item.league_id else 'all leagues'!r}, "
        f"item {item.label!r}"
        for item in rows.order_by("pk")[:LISTED]
    ]
    if total > LISTED:
        lines.append(f"and {total - LISTED} more")
    raise RuntimeError(
        "Cannot drop the old custom inspection items: the table still holds "
        f"{total} row(s); nothing was deleted. Move or remove them first:\n" + "\n".join(lines)
    )


class Migration(migrations.Migration):
    dependencies = [("soccer", "0067_merge_inspection_and_labels")]
    operations = [
        migrations.RunPython(refuse_if_any_custom_item, migrations.RunPython.noop),
        migrations.DeleteModel(name="InspectionCustomItem"),
    ]
