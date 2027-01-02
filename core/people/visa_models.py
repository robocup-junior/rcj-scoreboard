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
from django.utils.translation import gettext_lazy as _

from core.storage import delete_storage_file_on_commit


class VisaLettersBy(models.TextChoices):
    """Who sends a tournament's visa invitation letters."""

    CVENT = "cvent", "Cvent"  # not translated
    ORGANIZERS = "organizers", _("The organizers")


def visa_letter_path(instance, filename):
    """media/visa-letters/<tournament_id>/<uuid>-<filename>: the uuid keeps two letters of one
    name apart, and the address is never served as public media."""
    return f"visa-letters/{instance.tournament_id}/{uuid.uuid4().hex}-{filename}"


class VisaLetter(models.Model):
    """The visa invitation letter the organizers uploaded for one volunteer. Replacing it makes a
    new row, so the old file goes with the old row. It belongs to the account it was sent to: a
    volunteer whose account is changed later does not open it. It is a record of the tournament:
    once the application is deleted it stays, without ``person`` and under ``name``."""

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="visa_letters"
    )
    person = models.OneToOneField(
        "core.Person", on_delete=models.SET_NULL, null=True, related_name="visa_letter_file"
    )
    name = models.CharField(
        max_length=255,
        help_text="The volunteer's name at the upload.",  # not translated
    )
    account = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
        help_text="The volunteer's account at the upload; "  # not translated
        "empty once that account is deleted.",
    )
    file = models.FileField(upload_to=visa_letter_path, max_length=255)
    original_name = models.CharField(max_length=255)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        # The audit entry's name: never the file's, which may name the volunteer.
        return "Visa letter"  # not translated


def detach_letter(person) -> None:
    """Before ``person`` is deleted: their letter stays (``core.people.visa_letters.kept_letters``),
    without its link to them. The delete would clear the link, too, but leave no entry in the
    activity log."""
    letter = VisaLetter.objects.filter(person=person).first()
    if letter is not None:
        letter.person = None
        letter.save(update_fields=["person"])


@receiver(post_delete, sender=VisaLetter)
def _delete_visa_letter(sender, instance, **kwargs):
    """Remove the stored file with its row: on a replacement or a removal."""
    delete_storage_file_on_commit(instance.file, "visa letter")
