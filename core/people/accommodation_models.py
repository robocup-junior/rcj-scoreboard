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
from django.utils.translation import gettext_lazy as _
from django.utils.translation import override, pgettext_lazy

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
    beds = models.PositiveIntegerField(_("Beds per night"), null=True, blank=True)
    #: The nights whose beds differ from ``beds``: the ISO date a night starts on → its beds.
    night_beds = models.JSONField(default=dict, blank=True)
    parent = models.ForeignKey(
        "self", on_delete=models.CASCADE, null=True, blank=True, related_name="children"
    )
    #: Where volunteers sleep whose roles name no block. Exactly one block has it.
    is_default = models.BooleanField(_("Default"), default=False)
    #: The texts in the tournament's other languages (core.i18n.content).
    translations = models.JSONField(default=dict, db_default={}, blank=True)

    class Meta:
        ordering = ["name", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "name"],
                name="core_accommodationblock_name_uniq",
                violation_error_message=_("There is already a block with that name."),
            ),
        ]

    def __str__(self) -> str:
        return self.name


class AccommodationRequest(models.Model):
    """One volunteer's request for a bed: the nights, the proof of travel and the decision.

    In the regular approval mode the LOC's confirmation is final. In the international one a bed
    needs both sides, in either order: the first is ``CONFIRMED_INTERNATIONAL`` or
    ``CONFIRMED_LOCAL``, the last ``CONFIRMED`` (a role can let the LOC confirm alone). ``block``
    is set once a side confirmed (or a confirmer moves it); before that the block picked for the
    volunteer, else their roles name it.

    A change the LOC makes to a ``CONFIRMED`` bed that needs both sides waits for the
    international side in ``change_*`` (``changed_at`` set): it holds the beds at once, while the
    volunteer still sees ``confirmed_nights`` and ``block``. It is final once the international
    side confirms it or the tournament's hold hours pass (``core.people.accommodation_change``)."""

    class State(models.TextChoices):
        ASKED = "asked", pgettext_lazy("bed request", "Asked")
        CONFIRMED_INTERNATIONAL = "international", _("Confirmed by the international side")
        CONFIRMED_LOCAL = "loc", _("Confirmed by the LOC")
        CONFIRMED = "confirmed", pgettext_lazy("bed request", "Confirmed")
        WAITLISTED = "waitlist", _("Waiting list")
        REWORK = "rework", pgettext_lazy("bed request", "Sent back")
        DECLINED = "declined", pgettext_lazy("bed request", "Declined")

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
        help_text=_("For example the password of the link."),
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
    international_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    international_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="Who confirmed for the LOC, "  # not translated
        "declined, sent the request back or put it on the waiting list.",
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    change_nights = models.JSONField(default=list, blank=True)
    change_block = models.ForeignKey(
        "core.AccommodationBlock",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    change_note = models.TextField(blank=True, default="")
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    #: When the LOC saved the change still waiting; None: no change waits.
    changed_at = models.DateTimeField(null=True, blank=True)
    #: The pks of the blocks the volunteer's roles named when the LOC last confirmed the bed:
    #: once they name others, the LOC checks the block (``accommodation.beds_astray``).
    role_blocks_seen = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        with override("en"):  # the activity log stores it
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
        return "Proof of travel"  # not translated


@receiver(post_delete, sender=ProofFile)
def _delete_proof_file(sender, instance, **kwargs):
    """Remove the stored file with its row: on withdrawal, a retracted application, the
    archive, or the volunteer deleting it."""
    delete_storage_file_on_commit(instance.file, "proof of travel")  # not translated
