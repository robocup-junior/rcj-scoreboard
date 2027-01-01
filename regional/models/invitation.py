"""Invitations by e-mail: to a seat on a region's board, or to act for an institution."""

import datetime

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from regional import leagues
from regional.models.institution import Institution
from regional.models.people import Seat
from regional.models.region import Region

USER = settings.AUTH_USER_MODEL

#: An invitation can be accepted for this many days after it was sent.
KEPT_DAYS = 14


class Invitation(models.Model):
    """One mailed invitation. Written and read through ``regional.invitations``.

    The link in the mail carries a random token; only its SHA-256 is kept here, so a copy of
    this table opens no invitation. Nothing here says whether ``email`` has an account.
    """

    class Kind(models.TextChoices):
        BOARD_SEAT = "seat", "A seat on the board"
        INSTITUTION_ADMIN = "institution", "Institution admin"

    region = models.ForeignKey(Region, on_delete=models.CASCADE, related_name="invitations")
    #: Lower case, as typed otherwise.
    email = models.EmailField()
    kind = models.CharField(max_length=12, choices=Kind.choices)
    institution = models.ForeignKey(
        Institution, on_delete=models.CASCADE, null=True, blank=True, related_name="invitations"
    )
    # The seat the person gets on accepting; empty on an invitation to an institution.
    role = models.CharField(max_length=10, choices=Seat.Role.choices, blank=True, default="")
    branch = models.CharField(max_length=6, choices=leagues.BRANCH_CHOICES, blank=True, default="")
    league = models.CharField(max_length=40, blank=True, default="")
    starts_on = models.DateField(null=True, blank=True)

    token_hash = models.CharField(max_length=64, unique=True)
    invited_by = models.ForeignKey(USER, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    accepted_at = models.DateTimeField(null=True, blank=True)
    accepted_by = models.ForeignKey(
        USER, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    taken_back_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            # One open invitation for an address, a region and a kind. An expired one is
            # deleted before the next is written (``regional.invitations.invite``).
            models.UniqueConstraint(
                fields=["region", "email", "kind"],
                condition=Q(accepted_at__isnull=True, taken_back_at__isnull=True),
                name="regional_invitation_open_once",
            ),
            models.CheckConstraint(
                condition=Q(kind="institution", institution__isnull=False)
                | Q(kind="seat", institution__isnull=True, starts_on__isnull=False),
                name="regional_invitation_kind_fields",
            ),
        ]

    def __str__(self):
        return f"Invitation to {self.what}"

    @property
    def expires_at(self) -> datetime.datetime:
        return self.created_at + datetime.timedelta(days=KEPT_DAYS)

    def is_open(self, now: datetime.datetime | None = None) -> bool:
        """Not accepted, not taken back and not older than ``KEPT_DAYS``."""
        if self.accepted_at or self.taken_back_at:
            return False
        return (now or timezone.now()) < self.expires_at

    @property
    def seat_title(self) -> str:
        """The seat as the board page names it: "Representative, RoboCupSoccer Middle Size"."""
        return Seat(role=self.role, branch=self.branch, league=self.league).title

    @property
    def what(self) -> str:
        """What the person is invited to, to finish "You are invited to ..."."""
        if self.kind == self.Kind.INSTITUTION_ADMIN:
            return f"act for {self.institution.name} in {self.region.name}"
        return f"a seat on the board of {self.region.name}: {self.seat_title}"
