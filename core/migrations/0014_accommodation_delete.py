from django.db import migrations

from ._delete_actions import set_delete_actions


# Leave ProofFile protected: deleting the row in SQL would skip its storage cleanup.
# The rollback command removes proofs before the previous app handles requests.
RELATIONS = {
    "AccommodationBlock": ("tournament", "parent"),
    "AccommodationRequest": (
        "person", "block", "change_block", "decided_by", "international_by", "changed_by"
    ),
    "Person": ("accommodation_block",),
    "Role": ("accommodation_block",),
    "ApplicationDecision": ("skip_asked", "skipped_by"),
    "Enquiry": ("unassigned_from",),
}


def forwards(apps, schema_editor):
    set_delete_actions(apps, schema_editor, RELATIONS)


def backwards(apps, schema_editor):
    set_delete_actions(apps, schema_editor, RELATIONS, restore=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0013_accommodation"), ("core", "0013_archive_registration")]
    operations = [migrations.RunPython(forwards, backwards)]
