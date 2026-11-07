"""A document with ``enabled=False`` that is not Off would switch on once ``enabled`` is dropped
(0011): set it to Off first. Kept apart from the RemoveField because Postgres refuses data and
schema changes on one table in one transaction. Reverse is a no-op."""

from collections import Counter

from django.db import migrations

from core.migration_audit import summary


def keep_off(apps, schema_editor):
    Document = apps.get_model("documents", "Document")
    rows = Document.objects.filter(enabled=False).exclude(requirement="off")
    counts = Counter(rows.values_list("tournament_id", flat=True))
    rows.update(requirement="off")
    for tournament_id, n in sorted(counts.items()):
        summary(
            apps,
            tournament_id=tournament_id,
            changes={"documents": ["on", f"{n} disabled document(s) set to Off"]},
            note=f"{n} disabled document(s) are now Off, so they stay off.",
            migration="documents.0010_keep_disabled_documents_off",
        )


class Migration(migrations.Migration):
    dependencies = [("documents", "0009_drop_template_key")]

    operations = [migrations.RunPython(keep_off, migrations.RunPython.noop)]
