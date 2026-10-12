"""Volunteer manager: host-configurable roles and past events, volunteer profiles,
their ranked role preferences, and the roles they were actually assigned.

Roles belong to the tournament's own ``core.League`` rows (or to none: general roles),
so staffing and competition never drift apart. A volunteer never picks a league: their
league family follows from their first league-bound role, unless a host overrides it.

Lives beside ``core.models`` (which imports it, so Django registers these under the
``core`` app label) only to keep that module readable. FKs are declared as strings so
this module never imports ``core.models`` back at import time.
"""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import (
    MaxLengthValidator,
    MaxValueValidator,
    MinValueValidator,
)
from django.db import models
from django.db.models import F, OuterRef, Subquery, Value
from django.db.models.functions import Coalesce, NullIf
from django.db.models.signals import m2m_changed
from django.dispatch import receiver
from django_countries.fields import CountryField


def league_type_choices():
    """``League.Type``, read lazily: ``core.models`` imports this module."""
    from core.models import League

    return League.Type.choices


class VolunteerRole(models.Model):
    """A role a volunteer can prefer or be assigned (Maze Judge, Referee, ...).

    ``league`` may be NULL: those are general roles (registration desk, IT, ...) that
    exist without picking a league, which is what makes a volunteer record usable for
    access control alone.
    """

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="volunteer_roles"
    )
    league = models.ForeignKey(
        "core.League",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="volunteer_roles",
        help_text="Leave empty for a general role that belongs to no league.",
    )
    name = models.CharField(max_length=60)
    position = models.PositiveIntegerField(
        default=0, help_text="Display order within the league (low first)."
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # nulls_first pinned explicitly so SQLite and PostgreSQL order alike: general
        # roles (no league) sort ahead of league-bound ones.
        ordering = [
            models.F("league__order").asc(nulls_first=True),
            "league__name",
            "position",
            "name",
            "id",
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "league", "name"],
                condition=models.Q(league__isnull=False),
                name="core_volunteerrole_league_name_uniq",
                violation_error_message="This league already has a role with that name.",
            ),
            models.UniqueConstraint(
                fields=["tournament", "name"],
                condition=models.Q(league__isnull=True),
                name="core_volunteerrole_general_name_uniq",
                violation_error_message="There is already a general role with that name.",
            ),
        ]

    def __str__(self):
        return self.label

    @property
    def label(self) -> str:
        """``RMZ Judge``: the league's short name in front; general roles stay bare."""
        return f"{self.league.abbrev} {self.name}" if self.league_id else self.name

    def clean(self):
        super().clean()
        if self.league_id is None or self.tournament_id is None:
            return
        if self.league.tournament_id != self.tournament_id:
            raise ValidationError({"league": "League must belong to the same tournament."})


class VolunteerEvent(models.Model):
    """A past event volunteers tick as RoboCup experience (host-managed list)."""

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="volunteer_events"
    )
    name = models.CharField(max_length=120, help_text="For example 'RoboCup Bordeaux'.")
    year = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1990), MaxValueValidator(2100)]
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-year", "name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "name", "year"], name="core_volunteerevent_name_year_uniq"
            )
        ]

    def __str__(self):
        return f"{self.name} ({self.year})"


class VolunteerQuerySet(models.QuerySet):
    def with_league_types(self):
        """Annotate ``auto_league_type`` and ``effective_league_type``.

        Auto is the league family of the best-ranked preferred role that has a league;
        general roles say nothing about it, so they are skipped. A stored ``league_type``
        (the host's override) wins. A subquery, because a join would multiply the rows.
        """
        return self.annotate(
            auto_league_type=Subquery(
                VolunteerRolePreference.objects.filter(
                    volunteer=OuterRef("pk"), role__league__isnull=False
                )
                .order_by("rank")
                .values("role__league__league_type")[:1]
            )
        ).annotate(
            effective_league_type=Coalesce(NullIf(F("league_type"), Value("")), "auto_league_type")
        )


class Volunteer(models.Model):
    """A person offering to help at this tournament.

    Holds personal data (gender, age, country): host-only in every view. ``notes`` is
    free text and must not collect anything more sensitive.
    """

    class Gender(models.TextChoices):
        MALE = "male", "Male"
        FEMALE = "female", "Female"
        UNISEX = "unisex", "Unisex"

    class English(models.TextChoices):
        NONE = "none", "None"
        BASIC = "basic", "Basic"
        INTERMEDIATE = "intermediate", "Intermediate"
        FLUENT = "fluent", "Fluent"
        NATIVE = "native", "Native"

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="volunteers"
    )
    external_id = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text=(
            "This person's id in the system the CSV comes from. Re-imports match on it "
            "first, so a corrected export updates people instead of duplicating them."
        ),
    )
    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)
    email = models.EmailField(
        blank=True,
        default="",
        help_text="Contact address; the fallback a re-import matches on when there is no id.",
    )
    gender = models.CharField(max_length=10, choices=Gender.choices, blank=True, default="")
    age = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MinValueValidator(10), MaxValueValidator(120)]
    )
    country = CountryField(blank=True)
    english_proficiency = models.CharField(
        max_length=12, choices=English.choices, blank=True, default=""
    )
    experience = models.ManyToManyField(
        VolunteerEvent,
        blank=True,
        related_name="volunteers",
        help_text="Past events this volunteer worked at.",
    )
    notes = models.TextField(
        blank=True,
        default="",
        max_length=1000,
        validators=[MaxLengthValidator(1000)],
        help_text=(
            "Operational notes only. Do NOT store passport numbers, "
            "emergency contacts, or other sensitive personal data."
        ),
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="volunteer_records",
        help_text="Login account, so the volunteer can be granted access to this tournament.",
    )
    league_type = models.CharField(
        max_length=16,
        choices=league_type_choices,
        blank=True,
        default="",
        help_text=(
            "Leave on Auto to follow the league of the first preferred role that has one; "
            "pick a type to override it."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = VolunteerQuerySet.as_manager()

    class Meta:
        ordering = ["last_name", "first_name", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(league_type__in=["", "soccer", "rescue", "onstage"]),
                name="core_volunteer_league_type_valid",
            ),
            models.UniqueConstraint(
                fields=["tournament", "user"],
                condition=models.Q(user__isnull=False),
                name="core_volunteer_one_account_per_tournament",
                violation_error_message=(
                    "That login account is already linked to another volunteer here."
                ),
            ),
            models.UniqueConstraint(
                fields=["tournament", "email"],
                condition=~models.Q(email=""),
                name="core_volunteer_email_per_tournament",
                violation_error_message=(
                    "Another volunteer in this tournament already uses that email address."
                ),
            ),
            models.UniqueConstraint(
                fields=["tournament", "external_id"],
                condition=~models.Q(external_id=""),
                name="core_volunteer_external_id_per_tournament",
                violation_error_message=(
                    "Another volunteer in this tournament already has that id."
                ),
            ),
        ]

    def __str__(self):
        return f"{self.last_name}, {self.first_name}"

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}"

    def clean(self):
        super().clean()
        # Normalised here so the partial unique index can't be bypassed by case.
        self.email = (self.email or "").strip().lower()


def next_external_id(tournament) -> str:
    """One past the highest numeric id in this tournament, or ``"1"`` when there is none.

    Only digit-only ids count: a third-party system may use anything as a key, and
    guessing a successor for ``VOL-2026/a`` would be worse than suggesting nothing.
    """
    highest = 0
    for value in tournament.volunteers.exclude(external_id="").values_list(
        "external_id", flat=True
    ):
        if value.isdigit():
            highest = max(highest, int(value))
    return str(highest + 1)


class _VolunteerRoleLink(models.Model):
    """Volunteer-to-role row: a ranked wish or an actual assignment."""

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        abstract = True

    def clean(self):
        super().clean()
        if self.volunteer_id is None or self.role_id is None:
            return
        if self.role.tournament_id != self.volunteer.tournament_id:
            raise ValidationError({"role": "Role must belong to the volunteer's tournament."})


class VolunteerRolePreference(_VolunteerRoleLink):
    """A ranked role wish; 1 = first choice. The first league-bound one sets the league type."""

    volunteer = models.ForeignKey(
        Volunteer, on_delete=models.CASCADE, related_name="role_preferences"
    )
    role = models.ForeignKey(VolunteerRole, on_delete=models.CASCADE, related_name="preferences")
    rank = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1)], help_text="1 = first choice."
    )

    class Meta:
        ordering = ["rank", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["volunteer", "role"], name="core_volrolepref_volunteer_role_uniq"
            ),
            models.UniqueConstraint(
                fields=["volunteer", "rank"], name="core_volrolepref_volunteer_rank_uniq"
            ),
        ]

    def __str__(self):
        return f"{self.volunteer} wants {self.role}"

    @classmethod
    def sync(cls, volunteer, wanted) -> None:
        """Make ``volunteer``'s wishes exactly the role pks in ``wanted``, ranked in its order."""
        wanted = list(dict.fromkeys(wanted))
        rows = cls.objects.filter(volunteer=volunteer)
        if wanted == list(rows.order_by("rank").values_list("role_id", flat=True)):
            return
        # Replaced wholesale: re-ranking in place would trip the unique rank index.
        rows.delete()
        cls.objects.bulk_create(
            cls(volunteer=volunteer, role_id=pk, rank=rank)
            for rank, pk in enumerate(wanted, start=1)
        )


class VolunteerAssignment(_VolunteerRoleLink):
    """The role a volunteer actually got, independent of what they asked for."""

    volunteer = models.ForeignKey(Volunteer, on_delete=models.CASCADE, related_name="assignments")
    role = models.ForeignKey(VolunteerRole, on_delete=models.CASCADE, related_name="assignments")

    class Meta:
        ordering = ["role", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["volunteer", "role"], name="core_volunteerassignment_uniq"
            )
        ]

    def __str__(self):
        return f"{self.volunteer} -> {self.role}"

    @classmethod
    def sync(cls, volunteer, wanted) -> None:
        """Make ``volunteer``'s assignments exactly the role pks in ``wanted``."""
        wanted = set(wanted)
        stored = set(cls.objects.filter(volunteer=volunteer).values_list("role_id", flat=True))
        if wanted == stored:
            return
        cls.objects.filter(volunteer=volunteer, role_id__in=stored - wanted).delete()
        cls.objects.bulk_create(cls(volunteer=volunteer, role_id=pk) for pk in wanted - stored)


@receiver(m2m_changed, sender=Volunteer.experience.through)
def _validate_volunteer_experience_invariant(sender, instance, action, pk_set, reverse, **kwargs):
    """``volunteer.experience.add`` bypasses ``clean()``; keep events in-tournament."""
    if action != "pre_add" or not pk_set:
        return
    if reverse:
        volunteers = Volunteer.objects.filter(pk__in=pk_set).exclude(
            tournament_id=instance.tournament_id
        )
        names = ", ".join(str(v) for v in volunteers.order_by("last_name", "first_name"))
    else:
        events = VolunteerEvent.objects.filter(pk__in=pk_set).exclude(
            tournament_id=instance.tournament_id
        )
        names = ", ".join(str(e) for e in events.order_by("-year", "name"))
    if names:
        raise ValueError(f"Cannot link volunteer experience across tournaments: {names}")
