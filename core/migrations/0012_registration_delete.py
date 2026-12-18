from django.db import migrations

from ._delete_actions import set_delete_actions


RELATIONS = {"RegistrationCase": ("person", "added_by", "sent_by", "registered_by")}


def forwards(apps, schema_editor):
    set_delete_actions(apps, schema_editor, RELATIONS)


def backwards(apps, schema_editor):
    set_delete_actions(apps, schema_editor, RELATIONS, restore=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0011_registration"), ("core", "0011_archive_diet")]
    operations = [migrations.RunPython(forwards, backwards)]
