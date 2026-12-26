"""A region being founded, the people in it, the institutions and teams behind it."""

import datetime

from django.conf import settings
from django.db import models
from django.utils import timezone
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
        ADMITTED = "admitted", "Let in"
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
        return self.state in (self.State.ADMITTED, self.State.ACCREDITED)

    def missing_for_admission(self) -> list[str]:
        """What still keeps a site admin from letting the region in; empty when nothing does."""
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


class Member(models.Model):
    """One person's profile in a region: who they are to the people assessing the proposal."""

    class Founder(models.TextChoices):
        NO = "no", "Not a founder"
        ASKED = "asked", "Asked to join"
        YES = "yes", "Founder"

    region = models.ForeignKey(Region, on_delete=models.CASCADE, related_name="members")
    user = models.ForeignKey(USER, on_delete=models.CASCADE, related_name="regional_profiles")
    name = models.CharField(max_length=120)
    affiliation = models.CharField(
        max_length=200, help_text="The school, university, club or company you belong to."
    )
    bio = models.TextField(
        blank=True,
        default="",
        max_length=1200,
        help_text="Optional. A few lines on what you have done in robotics or RoboCup.",
    )
    contact = models.CharField(
        max_length=200,
        blank=True,
        default="",
        help_text="Optional. How the reviewers can reach you, besides your account's email.",
    )
    contact_public = models.BooleanField(
        default=False, help_text="Show the contact line on the region's public page."
    )
    founder = models.CharField(max_length=6, choices=Founder.choices, default=Founder.NO)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.UniqueConstraint(fields=["region", "user"], name="regional_member_once"),
        ]

    def __str__(self):
        return self.name

    @property
    def is_founder(self) -> bool:
        return self.founder == self.Founder.YES


class Seat(models.Model):
    """A place on the region's board for a term: a chair, a league's representative, a member."""

    class Role(models.TextChoices):
        CHAIR = "chair", "Chair"
        LEAGUE_REP = "league_rep", "League representative"
        MEMBER = "member", "Member"

    region = models.ForeignKey(Region, on_delete=models.CASCADE, related_name="seats")
    member = models.ForeignKey(Member, on_delete=models.CASCADE, related_name="seats")
    role = models.CharField(max_length=10, choices=Role.choices)
    branch = models.CharField(max_length=6, choices=leagues.BRANCH_CHOICES)
    league = models.CharField(max_length=40, blank=True, default="")
    starts_on = models.DateField()
    ends_on = models.DateField()
    left_on = models.DateField(null=True, blank=True)
    election = models.ForeignKey(
        "regional.Election", on_delete=models.SET_NULL, null=True, blank=True, related_name="seats"
    )
    by_hand = models.BooleanField(
        default=False, help_text="Entered by a founder or chair, not the result of an election."
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["branch", "role", "league", "starts_on", "id"]

    def __str__(self):
        return f"{self.title}: {self.member}"

    @property
    def title(self) -> str:
        branch = leagues.BRANCH_NAMES[self.branch]
        if self.role == self.Role.CHAIR:
            return f"Chair, {branch}"
        if self.role == self.Role.LEAGUE_REP:
            return f"Representative, {leagues.league_name(self.league)}"
        return f"Member, {branch}"

    @property
    def last_day(self) -> datetime.date:
        return min(self.ends_on, self.left_on) if self.left_on else self.ends_on

    def is_current(self, today: datetime.date | None = None) -> bool:
        today = today or timezone.localdate()
        return self.starts_on <= today <= self.last_day

    def term_state(self, today: datetime.date | None = None) -> str:
        today = today or timezone.localdate()
        if today < self.starts_on:
            return "Not started"
        if today > self.last_day:
            return "Ended"
        return "Running"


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
