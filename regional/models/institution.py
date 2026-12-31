"""The institutions that back a region and the teams they vouch for."""

from django.conf import settings
from django.db import models
from django_countries import countries

from regional import leagues
from regional.models.region import Region

USER = settings.AUTH_USER_MODEL


class Institution(models.Model):
    """A school, university or club that backs the region and vouches for its teams."""

    class Kind(models.TextChoices):
        SCHOOL = "school", "School"
        UNIVERSITY = "university", "University"
        CLUB = "club", "Club or association"
        COMPANY = "company", "Company"
        OTHER = "other", "Other"

    region = models.ForeignKey(Region, on_delete=models.CASCADE, related_name="institutions")
    name = models.CharField(max_length=200)
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.SCHOOL)
    country = models.CharField(max_length=2)
    website = models.URLField(blank=True, default="")
    account = models.ForeignKey(
        USER, on_delete=models.PROTECT, related_name="regional_institutions"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    confirmed_at = models.DateTimeField(null=True, blank=True)
    confirmed_by = models.ForeignKey(
        USER, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    # The letter of intent: signed here by the institution's account, or a scan a founder uploads.
    letter_leagues = models.JSONField(default=list, blank=True)
    letter_resources = models.TextField(blank=True, default="")
    letter_roadmap = models.TextField(blank=True, default="")
    letter_signed_at = models.DateTimeField(null=True, blank=True)
    letter_signed_by = models.ForeignKey(
        USER, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    letter_signed_name = models.CharField(max_length=160, blank=True, default="")
    letter_scan = models.FileField(upload_to="regional/letters/", blank=True)
    letter_scan_by = models.ForeignKey(
        USER, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.UniqueConstraint(fields=["region", "name"], name="regional_institution_once"),
        ]

    def __str__(self):
        return self.name

    @property
    def has_letter(self) -> bool:
        return bool(self.letter_signed_at or self.letter_scan)

    @property
    def country_name(self) -> str:
        return countries.name(self.country) or self.country

    @property
    def letter_league_names(self) -> list[str]:
        return [leagues.league_name(key) for key in self.letter_leagues]


class StandInTeam(models.Model):
    """A team of the region, as little of one as an election needs: a name, a league, a mentor.

    A stand-in. Team profiles (Prehistoriq Shape 46) replace it; until then a team exists here
    once its mentor has entered it and its institution's account has confirmed it. A confirmed
    team has one vote in the election of its league's representative, cast by the mentor.
    """

    region = models.ForeignKey(Region, on_delete=models.CASCADE, related_name="teams")
    institution = models.ForeignKey(Institution, on_delete=models.CASCADE, related_name="teams")
    name = models.CharField(max_length=120)
    league = models.CharField(max_length=40)
    mentor = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="regional_teams")
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    confirmed_by = models.ForeignKey(
        USER, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ["league", "name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["institution", "league", "name"], name="regional_team_once"
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def league_name(self) -> str:
        return leagues.league_name(self.league)
