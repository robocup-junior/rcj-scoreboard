"""Drops ``Document.enabled``: after 0010 it equals ``requirement != "off"``. Reverse brings the
column back and sets it from the requirement."""

from django.db import migrations


def _restore_enabled(apps, schema_editor):
    Document = apps.get_model("documents", "Document")
    Document.objects.exclude(requirement="off").update(enabled=True)


class Migration(migrations.Migration):
    dependencies = [("documents", "0010_keep_disabled_documents_off")]

    operations = [
        migrations.RunPython(migrations.RunPython.noop, _restore_enabled),
        migrations.RemoveField(model_name="document", name="enabled"),
    ]
