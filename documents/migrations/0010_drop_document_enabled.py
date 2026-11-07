"""Drops ``Document.enabled``: it always equalled ``requirement != "off"``. Reverse brings the
column back and sets it from the requirement."""

from django.db import migrations


def _restore_enabled(apps, schema_editor):
    Document = apps.get_model("documents", "Document")
    Document.objects.exclude(requirement="off").update(enabled=True)


class Migration(migrations.Migration):
    dependencies = [("documents", "0009_drop_template_key")]

    operations = [
        migrations.RunPython(migrations.RunPython.noop, _restore_enabled),
        migrations.RemoveField(model_name="document", name="enabled"),
    ]
