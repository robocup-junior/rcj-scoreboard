"""On site (Shape 6): the check-in points of a tournament, who was checked in at each and when,
and who collected a food voucher on which day.

A point without a tournament is one of the site's default points; a tournament's points are
copies of them (``source``) that its organizers rename, add to and delete
(``core.people.onsite``). A point is checked in once per volunteer (arrival, a referee
training), or once on each tournament day (``daily``). Check-ins and vouchers are tournament
records: archiving keeps them, and a volunteer who has one has helped, so their application can
no longer be retracted (``core.people.retract.helped``).

Lives beside ``core.models`` (which imports it, so Django registers the models under the
``core`` app label); FKs are declared as strings so this module never imports it back.
"""

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

POINT_NAME_MAX = 60


class CheckinPoint(models.Model):
    """A place or moment a volunteer is checked in at: the site's default (no tournament) or a
    tournament's own."""

    tournament = models.ForeignKey(
        "core.Tournament",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="checkin_points",
        help_text="Empty: one of the site's default points, copied to a tournament.",  # not translated
    )
    source = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="copies",
        help_text="The site's default point this one was copied from.",  # not translated
    )
    name = models.CharField(max_length=POINT_NAME_MAX)
    daily = models.BooleanField(
        _("Each day"),
        default=False,
        help_text=_("On: a volunteer is checked in here on every tournament day. Off: once."),
    )
    day = models.DateField(
        null=True,
        blank=True,
        help_text="A point checked in once may be on one day "  # not translated
        "(a referee training). Empty: any day.",
    )
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "name"],
                condition=models.Q(tournament__isnull=False),
                name="core_checkinpoint_unique_name",
            ),
            models.UniqueConstraint(
                fields=["name"],
                condition=models.Q(tournament__isnull=True),
                name="core_checkinpoint_unique_site_name",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class Checkin(models.Model):
    """A volunteer checked in at a point on a tournament day."""

    point = models.ForeignKey(CheckinPoint, on_delete=models.CASCADE, related_name="checkins")
    person = models.ForeignKey("core.Person", on_delete=models.CASCADE, related_name="checkins")
    day = models.DateField()
    at = models.DateTimeField(default=timezone.now)
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ["day", "at", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["point", "person", "day"], name="core_checkin_once_a_day"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.person} at {self.point} on {self.day}"


class VoucherIssue(models.Model):
    """A volunteer collected their food voucher of a tournament day."""

    person = models.ForeignKey("core.Person", on_delete=models.CASCADE, related_name="vouchers")
    day = models.DateField()
    at = models.DateTimeField(default=timezone.now)
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ["day", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["person", "day"], name="core_voucher_once_a_day"),
        ]

    def __str__(self) -> str:
        return f"{self.person}: voucher of {self.day}"
