"""A region being founded or accredited."""

from django.conf import settings
from django.db import models
from django_countries import countries

from regional import leagues

USER = settings.AUTH_USER_MODEL

#: Institutions with a letter of intent the Federation asks for before a region may apply.
INSTITUTIONS_NEEDED = 3


class Region(models.Model):
    """A region with a regional committee, or a group of people founding one.

    Not ``core.regions.Region``: that is the code-only list of regions tournaments are filed
    under. This one starts as a founders' proposal and only becomes public once the Federation
    has accredited it.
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

    created_by = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    reviewed_by = models.ForeignKey(
        USER, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.TextField(blank=True, default="")
    accredited_on = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["name", "id"]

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
        return self.state == self.State.ACCREDITED

    @property
    def may_hold_elections(self) -> bool:
        return self.state in (self.State.CHECKED, self.State.ACCREDITED)

    def missing_for_check(self) -> list[str]:
        """What still keeps the region from passing a site admin's check; empty when nothing
        does."""
        ready = [
            institution
            for institution in self.institutions.all()
            if institution.confirmed_at and institution.has_letter
        ]
        missing = []
        if len(ready) < INSTITUTIONS_NEEDED:
            missing.append(
                f"{INSTITUTIONS_NEEDED} confirmed institutions with a letter of intent "
                f"({len(ready)} so far)"
            )
        if not self.teams.filter(confirmed_at__isnull=False).exists():
            missing.append("one team confirmed by its institution")
        return missing
