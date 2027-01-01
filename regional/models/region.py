"""A region being founded or accredited."""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django_countries import countries

from core import regions as listed_regions
from regional import leagues

USER = settings.AUTH_USER_MODEL

#: Institutions with a letter of intent the Federation asks for before a region may apply.
INSTITUTIONS_NEEDED = 3


class Region(models.Model):
    """A region with a regional committee, or a group of people founding one.

    Not ``core.regions.Region``: that is the code-only list of regions tournaments are filed
    under, and ``listed_as`` names this region's entry in it. This one starts as a founders'
    proposal with a public page that says it is not official yet; the Federation's
    accreditation makes it official.
    """

    class State(models.TextChoices):
        FOUNDING = "founding", "Being founded"
        CHECKED = "checked", "Checked"
        ACCREDITED = "accredited", "Accredited"
        DECLINED = "declined", "Declined"

    name = models.CharField(max_length=120)
    slug = models.SlugField(max_length=120, unique=True)
    countries = models.JSONField(default=list, help_text="ISO 3166-1 alpha-2 codes")
    leagues = models.JSONField(default=list, help_text="Keys of regional.leagues")
    state = models.CharField(max_length=12, choices=State.choices, default=State.FOUNDING)

    # What the founders tell the reviewers, and later the Federation.
    previous_contact = models.TextField()
    motivation = models.TextField()
    organizational_affiliation = models.TextField()
    institutional_support = models.TextField()
    participants = models.TextField()
    website = models.URLField(blank=True, default="")
    listed_as = models.SlugField(
        max_length=60,
        blank=True,
        default="",
        help_text="The slug of the region's entry in core.regions; blank until it is named.",
    )
    added_with_committee = models.BooleanField(
        default=False,
        help_text="A site admin added the region with a committee it already had.",
    )

    created_by = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    reviewed_by = models.ForeignKey(
        USER, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.TextField(blank=True, default="")
    check_overruled = models.TextField(
        blank=True,
        default="",
        help_text="Why a site admin marked the region as checked although the check failed.",
    )
    accredited_on = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            # A declined region keeps the entry it named without holding it against others.
            models.UniqueConstraint(
                fields=["listed_as"],
                condition=~Q(listed_as="") & ~Q(state="declined"),
                name="regional_region_listed_once",
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def country_names(self) -> list[str]:
        return [countries.name(code) or code for code in self.countries]

    @property
    def league_names(self) -> list[str]:
        return [leagues.league_name(key) for key in self.leagues]

    @property
    def is_public(self) -> bool:
        """Whether the region has a public page: from the start, and not once it is declined."""
        return self.state != self.State.DECLINED

    @property
    def is_official(self) -> bool:
        """Accredited by the Federation; until then the public page says it is not official."""
        return self.state == self.State.ACCREDITED

    @property
    def may_hold_elections(self) -> bool:
        """Elections run from the start; a site admin's check is not needed for them."""
        return self.state != self.State.DECLINED

    @property
    def is_checked(self) -> bool:
        """A site admin has checked the region, which the application waits for."""
        return self.state in (self.State.CHECKED, self.State.ACCREDITED)

    @property
    def listed_entry(self) -> listed_regions.Region | None:
        """The entry of the scoreboard's list the region named, when the list has it today."""
        return listed_regions.REGIONS.get(self.listed_as)
