"""Accommodation (Shape 4): the beds a tournament offers its volunteers, and each volunteer's
request for one.

The beds come in blocks (``AccommodationBlock``), which nest: a block inside another counts
toward it too. Each role names the block its volunteers sleep in (``Role.accommodation_block``);
a volunteer whose roles name none sleeps in the default block. A volunteer asks for a bed on
the nights they need one (``AccommodationRequest``) with their application or later, and, once
accepted, shows they travel to the tournament: files (``ProofFile``), a link, or both. The rules live in ``core.people.accommodation``.

The proof of travel is personal: only the volunteer and the bed confirmers see it, and it is
deleted when the request is withdrawn and when the tournament is archived. A retracted
application takes the request along (``core.people.retract.DELETED_WITH_APPLICATION``).

Lives beside ``core.models`` (which imports it, so Django registers the models under the
``core`` app label); FKs are declared as strings so this module never imports it back.
"""

import uuid

from django.conf import settings
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver

from core.storage import delete_storage_file_on_commit


class AccommodationBlock(models.Model):
    """Beds kept for the volunteers of some roles (Soccer, Rescue, ...): ``beds`` each night,
    unless ``night_beds`` gives a night another number. A block inside another (``parent``)
    counts toward it too, so the parent's beds cap its whole subtree; a block without beds of
    its own (only inside another) has no limit but its parent's."""

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="accommodation_blocks"
    )
    name = models.CharField(max_length=60)
    beds = models.PositiveIntegerField("Beds per night", null=True, blank=True)
    #: The nights whose beds differ from ``beds``: the ISO date a night starts on → its beds.
    night_beds = models.JSONField(default=dict, blank=True)
    parent = models.ForeignKey(
        "self", on_delete=models.CASCADE, null=True, blank=True, related_name="children"
    )
    #: Where volunteers sleep whose roles name no block. Exactly one block has it.
    is_default = models.BooleanField("Default", default=False)
    #: The texts in the tournament's other languages (core.i18n.content).
    translations = models.JSONField(default=dict, db_default={}, blank=True)

    class Meta:
        ordering = ["name", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "name"],
                name="core_accommodationblock_name_uniq",
                violation_error_message="There is already a block with that name.",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class AccommodationRequest(models.Model):
    """One volunteer's request for a bed: the nights, the proof of travel and the decision.

    ``block`` is set once the bed is confirmed; before that the block picked for the volunteer, else
    their roles, name it."""

    class State(models.TextChoices):
        ASKED = "asked", "Asked"
        CONFIRMED = "confirmed", "Confirmed"
        WAITLISTED = "waitlist", "Waiting list"
        REWORK = "rework", "Sent back"
        DECLINED = "declined", "Declined"

    person = models.OneToOneField(
        "core.Person", on_delete=models.CASCADE, related_name="accommodation"
    )
    #: ISO dates: the night that starts on each day, as the volunteer asked.
    nights = models.JSONField(default=list, blank=True)
    #: The nights a confirmer gave (they can differ from ``nights``); empty until confirmed.
    confirmed_nights = models.JSONField(default=list, blank=True)
    note = models.TextField(blank=True, default="")
    proof_link = models.URLField(max_length=500, blank=True, default="")
    proof_note = models.CharField(
        max_length=200,
        blank=True,
        default="",
        help_text="For example the password of the link.",
    )
    state = models.CharField(max_length=13, choices=State.choices, default=State.ASKED)
    #: What the confirmer told the volunteer with the last decision.
    decision_note = models.TextField(blank=True, default="")
    block = models.ForeignKey(
        "core.AccommodationBlock",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="requests",
    )
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="Who confirmed, declined, sent the request back or put it on the waiting list.",
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    #: The pks of the blocks the volunteer's roles named when the bed was last confirmed:
    #: once they name others, someone checks the block (``accommodation.beds_astray``).
    role_blocks_seen = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.person}: accommodation {self.get_state_display().lower()}"


def proof_file_path(instance, filename):
    """media/accommodation/<tournament_id>/<uuid>-<filename>: the uuid keeps two volunteers'
    ``ticket.pdf`` apart, and the address is never served as public media."""
    tournament_id = instance.request.person.tournament_id
    return f"accommodation/{tournament_id}/{uuid.uuid4().hex}-{filename}"


class ProofFile(models.Model):
    """One uploaded proof of travel (a ticket, a booking)."""

    request = models.ForeignKey(
        AccommodationRequest, on_delete=models.CASCADE, related_name="files"
    )
    file = models.FileField(upload_to=proof_file_path, max_length=255)
    original_name = models.CharField(max_length=255)
    size = models.PositiveBigIntegerField(default=0)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["pk"]

    def __str__(self) -> str:
        # The audit entry's name: never the file's, which may name the volunteer or the ticket.
        return "Proof of travel"


@receiver(post_delete, sender=ProofFile)
def _delete_proof_file(sender, instance, **kwargs):
    """Remove the stored file with its row: on withdrawal, a retracted application, the
    archive, or the volunteer deleting it."""
    delete_storage_file_on_commit(instance.file, "proof of travel")
