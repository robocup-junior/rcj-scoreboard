"""Visa invitation letters: who sends them, and the letter the organizers uploaded for a volunteer.

A volunteer asks for one on the volunteer form (``Person.visa_letter``). ``Tournament.visa_letters_by``
says who sends it: Cvent, which hears about it in the Cvent file (``core.people.cvent_export``), or
the organizers, who upload it (``core.people.visa_letters``).

Lives beside ``core.models`` (which imports it, so Django registers the model under the
``core`` app label); FKs are declared as strings so this module never imports it back.
"""

import uuid

from django.conf import settings
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver

from core.storage import delete_storage_file_on_commit


class VisaLettersBy(models.TextChoices):
    """Who sends a tournament's visa invitation letters."""

    CVENT = "cvent", "Cvent"
    ORGANIZERS = "organizers", "The organizers"


def visa_letter_path(instance, filename):
    """media/visa-letters/<tournament_id>/<uuid>-<filename>: the uuid keeps two letters of one
    name apart, and the address is never served as public media."""
    return f"visa-letters/{instance.person.tournament_id}/{uuid.uuid4().hex}-{filename}"


class VisaLetter(models.Model):
    """The visa invitation letter the organizers uploaded for one volunteer. Replacing it makes a
    new row, so the old file goes with the old row. It belongs to the account it was sent to: a
    volunteer whose account is changed later does not open it."""

    person = models.OneToOneField(
        "core.Person", on_delete=models.CASCADE, related_name="visa_letter_file"
    )
    account = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
        help_text="The volunteer's account at the upload; empty once that account is deleted.",
    )
    file = models.FileField(upload_to=visa_letter_path, max_length=255)
    original_name = models.CharField(max_length=255)

    def __str__(self) -> str:
        # The audit entry's name: never the file's, which may name the volunteer.
        return "Visa letter"


@receiver(post_delete, sender=VisaLetter)
def _delete_visa_letter(sender, instance, **kwargs):
    """Remove the stored file with its row: on a replacement, a removal, a deleted application
    or the archive."""
    delete_storage_file_on_commit(instance.file, "visa letter")
