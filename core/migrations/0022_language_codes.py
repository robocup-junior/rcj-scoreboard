"""Spoken languages are stored as codes ("en, de") instead of English names."""

from django.conf import global_settings
from django.db import migrations

_BATCH = 500


def _swap(entries, table):
    return list(dict.fromkeys(table.get(entry, entry) for entry in entries))


def _split(value):
    return [entry.strip() for entry in (value or "").split(",") if entry.strip()]


def _convert(apps, table):
    Person = apps.get_model("core", "Person")
    limit = Person._meta.get_field("languages").max_length
    changed = []
    for person in Person.objects.exclude(languages="").only("pk", "languages").iterator():
        value = ", ".join(_swap(_split(person.languages), table))
        if value != person.languages and len(value) <= limit:
            person.languages = value
            changed.append(person)
    Person.objects.bulk_update(changed, ["languages"], batch_size=_BATCH)

    Draft = apps.get_model("core", "ApplicationDraft")
    drafts = []
    for draft in Draft.objects.filter(data__has_key="languages").iterator():
        stored = draft.data["languages"]
        if not isinstance(stored, list):
            continue
        entries = _swap(stored, table)
        if entries != stored:
            draft.data = {**draft.data, "languages": entries}
            drafts.append(draft)
    # bulk_update leaves ``updated_at`` alone: the reminder counts from the volunteer's last save.
    Draft.objects.bulk_update(drafts, ["data"], batch_size=_BATCH)


def to_codes(apps, schema_editor):
    _convert(apps, {str(name): code for code, name in global_settings.LANGUAGES})


def to_names(apps, schema_editor):
    _convert(apps, {code: str(name) for code, name in global_settings.LANGUAGES})


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0021_user_language"),
    ]

    operations = [migrations.RunPython(to_codes, to_names)]
