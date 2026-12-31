"""The people of a region: each person's part in it, and the seats on its board."""

import datetime

from django.conf import settings
from django.db import models
from django.utils import timezone

from regional import leagues
from regional.models.region import Region

USER = settings.AUTH_USER_MODEL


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
