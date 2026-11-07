"""Audit entries written before the renames store the old foreign-key names in their change
diff (``profile``, ``config``, ``document``). Rewrite them to the new field names so Activity
still labels those fields. The reverse puts the old names back."""

from django.db import migrations

#: model (lower case) -> {old key: new key}, the ``RenameField`` steps of ``rescue.0017``.
RENAMED_KEYS = {
    "submission": {"profile": "portal", "config": "document"},
    "submissionversion": {"document": "submission"},
    "submissionfile": {"document": "submission"},
    "submissionimage": {"document": "submission"},
    "review": {"document": "submission"},
    "reviewblock": {"config": "document"},
}


def _rewrite(apps, mapping_for):
    LogEntry = apps.get_model("auditlog", "LogEntry")
    for model, renames in RENAMED_KEYS.items():
        mapping = mapping_for(renames)
        entries = LogEntry.objects.filter(
            content_type__app_label="documents", content_type__model=model
        ).exclude(changes__isnull=True)
        for entry in entries.iterator():
            changes = entry.changes
            if not isinstance(changes, dict) or not any(key in changes for key in mapping):
                continue
            entry.changes = {mapping.get(key, key): value for key, value in changes.items()}
            entry.save(update_fields=["changes"])


def forwards(apps, schema_editor):
    _rewrite(apps, lambda renames: renames)


def backwards(apps, schema_editor):
    _rewrite(apps, lambda renames: {new: old for old, new in renames.items()})


class Migration(migrations.Migration):
    dependencies = [
        ("auditlog", "0017_add_actor_email"),
        ("documents", "0002_table_names"),
    ]

    operations = [migrations.RunPython(forwards, backwards)]
