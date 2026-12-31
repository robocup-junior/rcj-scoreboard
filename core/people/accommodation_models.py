"""Accommodation (Shape 4): the beds a tournament offers its volunteers, and each volunteer's
request for one.

The beds come in blocks (``AccommodationBlock``), which nest: a block inside another counts
toward it too. Each role names the block its volunteers sleep in (``Role.accommodation_block``);
a volunteer whose roles name none sleeps in the default block. A volunteer only says on
their application that they would like support (``Person.accommodation_support``). Once accepted,
the organizers open the accommodation form for them (``AccommodationRequest``), where they give
their travel days and show they travel: files (``ProofFile``), a link, or both. The rules live in ``core.people.accommodation``.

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
from django.utils.translation import gettext_lazy as _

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
    #: What the volunteer reads once their bed here is confirmed.
    address = models.TextField(
        "Name, address and contact details", blank=True, default="", db_default=""
    )
    details = models.TextField("Room and shuttle details", blank=True, default="", db_default="")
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
    """One volunteer's accommodation form, opened by the organizers for an accepted volunteer
    who asked for support (``FORM``: not answered yet), and the decision on it.

    The volunteer answers whether they still come and need a bed (``answer``), then how and when
    they travel; the nights follow from the days they arrive and leave. The organizers confirm a
    bed (``confirmed_nights``, ``block``), send the form back with a note, or put it on the
    waiting list. A confirmed form is read-only for the volunteer until it is reopened."""

    class State(models.TextChoices):
        FORM = "form", "Form open"
        ASKED = "asked", "To confirm"
        CONFIRMED = "confirmed", "Confirmed"
        WAITLISTED = "waitlist", "Waiting list"
        REWORK = "rework", "Sent back"
        DECLINED = "declined", "No bed"
        NOT_NEEDED = "not_needed", "Not needed"

    class Answer(models.TextChoices):
        NEEDED = "needed", _("I am coming and need accommodation")
        NOT_NEEDED = "not_needed", _("I am coming and don't need accommodation")
        NOT_COMING = "not_coming", _("I can no longer come")

    class Travel(models.TextChoices):
        FLIGHT = "flight", _("Flight")
        TRAIN = "train", _("Train")
        BUS = "bus", _("Bus or coach")
        CAR = "car", _("Car")
        LOCAL = "local", _("I live nearby")
        OTHER = "other", _("Other")

    class Room(models.TextChoices):
        FEMALE = "female", _("Female only")
        MALE = "male", _("Male only")
        ANY = "any", _("Doesn't matter")

    #: Those whose traveller has to show a ticket.
    TICKETED = (Travel.FLIGHT, Travel.TRAIN)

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
    answer = models.CharField(
        max_length=10, choices=Answer.choices, blank=True, default="", db_default=""
    )
    travel_mode = models.CharField(
        max_length=8, choices=Travel.choices, blank=True, default="", db_default=""
    )
    arrives_on = models.DateField(null=True, blank=True)
    leaves_on = models.DateField(null=True, blank=True)
    room = models.CharField(
        max_length=6, choices=Room.choices, blank=True, default="", db_default=""
    )
    consented_at = models.DateTimeField(null=True, blank=True)
    answered_at = models.DateTimeField(null=True, blank=True)
    opened_at = models.DateTimeField(null=True, blank=True)
    opened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    due_on = models.DateField(null=True, blank=True, help_text="Answer the form by this day.")
    reminded_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="Who confirmed, released, sent back or put it on the waiting list.",
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    #: The pks of the blocks the volunteer's roles named when the bed was last confirmed:
    #: once they name others, an organizer checks the block (``accommodation.beds_astray``).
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
