"""Printed badges: the tournament's badge kinds, its other badges and its sheet layout.

A badge kind (Committee member, Participant, Mentor, Volunteer, and any the host adds) carries
the colour band or artwork every badge of that kind prints with (``core.badges.pdf``). Other
badges are the people with no role in the tournament (press, guests, exhibitors). The layout is
the badge and paper size the print form starts from.

Lives beside ``core.models`` (which imports it, so Django registers these under the ``core``
app label). FKs are declared as strings so this module never imports ``core.models`` back.
"""

from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models
from django.db.models.functions import Lower

from core.artwork_files import badge_path

COLOUR = RegexValidator(r"^#[0-9a-f]{6}$", "Use a color like #1f6fb2.")


def _mm(default, low, high):
    return models.DecimalField(
        max_digits=5,
        decimal_places=1,
        default=Decimal(default),
        validators=[MinValueValidator(Decimal(low)), MaxValueValidator(Decimal(high))],
    )


class BadgeKind(models.Model):
    """One kind of badge. Badges name it by ``key``, so the host can rename it freely. The four
    built-in kinds (``core.badges.kinds.SEED``) cannot be deleted: the roster maps onto them."""

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="badge_kinds"
    )
    key = models.SlugField(max_length=40)
    name = models.CharField(max_length=60)
    #: The band colour; blank prints the default band (``core.badges.pdf.DEFAULT_COLOUR``).
    colour = models.CharField("color", max_length=7, blank=True, default="", validators=[COLOUR])
    #: Artwork behind the whole badge, flattened to a PNG on upload; empty when none. Replacing
    #: it keeps the old file (``core.artwork_files``). db_default here and on
    #: ``artwork_original``: the previous release leaves these columns out of its INSERT while a
    #: deploy or a rollback runs.
    artwork = models.FileField(
        upload_to=badge_path,
        max_length=255,
        blank=True,
        default="",
        db_default="",
        db_column="artwork_file",
    )
    #: The upload as the host chose it (PDF, PNG or JPEG), only ever offered as a download;
    #: empty for artwork whose upload was not kept.
    artwork_original = models.FileField(
        upload_to=badge_path, max_length=255, blank=True, default="", db_default=""
    )
    artwork_name = models.CharField(max_length=200, blank=True, default="")
    order = models.PositiveSmallIntegerField(default=0)
    built_in = models.BooleanField(default=False)

    class Meta:
        ordering = ["order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "key"], name="core_badgekind_tournament_key_uniq"
            ),
            models.UniqueConstraint(
                "tournament", Lower("name"), name="core_badgekind_tournament_name_ci_uniq"
            ),
        ]

    def __str__(self):
        return self.name


class CustomBadge(models.Model):
    """A badge for someone with no role in the tournament. A blank name prints a write-in line."""

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="custom_badges"
    )
    name = models.CharField(max_length=120, blank=True, default="")
    line1 = models.CharField("Line 1", max_length=120, blank=True, default="")
    line2 = models.CharField("Line 2", max_length=120, blank=True, default="")
    #: A ``BadgeKind.key`` of the same tournament.
    kind = models.SlugField(max_length=40)

    class Meta:
        ordering = ["name", "id"]

    def __str__(self):
        return self.name or self.line1 or "Blank badge"


class BadgeLayout(models.Model):
    """The badge and paper size the print form starts from (millimetres). A tournament without a
    row uses the field defaults: 90 x 55 mm badges on A4 with a 10 mm margin."""

    tournament = models.OneToOneField(
        "core.Tournament", on_delete=models.CASCADE, related_name="badge_layout"
    )
    badge_width = _mm("90", "25", "500")
    badge_height = _mm("55", "20", "500")
    paper_width = _mm("210", "25", "1000")
    paper_height = _mm("297", "20", "1000")
    margin = _mm("10", "0", "100")
    #: Each badge on its own page the size of the badge (label printers); paper and margin unused.
    one_per_page = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.badge_width} x {self.badge_height} mm"
