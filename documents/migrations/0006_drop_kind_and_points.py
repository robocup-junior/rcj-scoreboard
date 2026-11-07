"""Drops what 0005 replaced: ``kind``, ``ranking_points``, the one-document constraint and
``MaterialsSeeded``. Separate from 0005 because Postgres refuses schema changes in the
transaction that just updated the table (pending trigger events).

Reverse: ``kind`` comes back (a Rescue league's first document is its ``document``, every other
row an item).
"""

from django.db import migrations


def restore_kinds(apps, schema_editor):
    Document = apps.get_model("documents", "Document")
    Document.objects.update(kind="item")
    seen = set()
    for row in Document.objects.filter(league__league_type="rescue").order_by("order", "id"):
        if row.league_id not in seen:
            seen.add(row.league_id)
            Document.objects.filter(pk=row.pk).update(kind="document")


class Migration(migrations.Migration):
    dependencies = [("documents", "0005_documents_are_items")]

    operations = [
        migrations.RemoveConstraint(model_name="document", name="rescuedocumentconfig_one_document"),
        migrations.RunPython(migrations.RunPython.noop, restore_kinds),
        migrations.RemoveField(model_name="document", name="kind"),
        migrations.RemoveField(model_name="document", name="ranking_points"),
        migrations.DeleteModel(name="MaterialsSeeded"),
    ]
