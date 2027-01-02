"""Referees, their availability / eligibility / conflicts, and match assignments."""

from decimal import Decimal

from auditlog.models import LogEntry
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models.signals import m2m_changed
from django.dispatch import receiver
from django.utils import timezone as dj_timezone
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy

from core.activity.audit import created_changes, log_bulk, not_yet_logged
from core.affiliation import home_region, validate_organizations, validate_regions
from soccer.models.match import Match

#: The default "experienced" level. The live value is per tournament: ``soccer.referees.experience``.
EXPERIENCED_LEVEL = Decimal("3.0")
#: 4.0 and up counts as very experienced (#382). A constant for now, to be tuned on real events.
VERY_EXPERIENCED_LEVEL = Decimal("4.0")


class Referee(models.Model):
    """The soccer add-on of a person (``core.Person``): their refereeing data and matches. The
    name, e-mail, sign-in account and notes are the person's."""

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="referees"
    )
    # RESTRICT, not PROTECT: deleting the person alone is refused, a tournament delete sweeps both.
    person = models.OneToOneField("core.Person", on_delete=models.RESTRICT, related_name="referee")
    active = models.BooleanField(default=True)
    experience_level = models.DecimalField(
        max_digits=3,
        decimal_places=1,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("5"))],
        help_text=_(
            "0\u20135, decimals allowed; the tournament's experienced level (3.0 unless an organizer "
            "changed it) or more counts as experienced"
        ),
    )
    past_events = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        verbose_name=_("Past tournaments refereed"),
        help_text=_("How many tournaments this person has refereed before. For information only."),
    )
    organizations = models.JSONField(
        default=list,
        blank=True,
        validators=[validate_organizations],
        verbose_name=_("Organizations / schools"),
        help_text=_(
            "Schools or clubs this person belongs to (several allowed). Staff only, "
            "never shown publicly."
        ),
    )
    regions = models.JSONField(
        default=list,
        blank=True,
        validators=[validate_regions],
        help_text=_(
            "This person's RCJ regions, home region first (several allowed). Staff only, "
            "never shown publicly."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # nulls_last pinned explicitly so SQLite and PostgreSQL order alike.
        ordering = [
            models.F("experience_level").desc(nulls_last=True),
            "person__last_name",
            "person__first_name",
            "id",
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(experience_level__isnull=True)
                | models.Q(experience_level__gte=0, experience_level__lte=5),
                name="referee_experience_level_0_to_5",
            ),
        ]

    def __str__(self):
        return str(self.person)

    def clean(self):
        super().clean()
        if (
            self.person_id is not None
            and self.tournament_id is not None
            and self.person.tournament_id != self.tournament_id
        ):
            raise ValidationError(
                {
                    "person": "Person must belong to the same tournament.",  # not translated
                }
            )

    @property
    def home_region(self) -> str:
        """The first listed region, used for grouping and counting ("" when none)."""
        return home_region(self.regions)

    @property
    def is_experienced(self) -> bool:
        from soccer.referees.experience import is_experienced

        return is_experienced(self.experience_level, self.tournament)


class RefereeLeagueEligibility(models.Model):
    """A league the referee *can* referee; ``wants`` marks the ones they also *want* (R32).

    A row without ``wants`` is "can, but only if needed": the referee planner uses it at a
    lower preference. Rows made before the split, and paths that do not ask, count as both.
    """

    referee = models.ForeignKey(
        Referee, on_delete=models.CASCADE, related_name="league_eligibilities"
    )
    league = models.ForeignKey(
        "core.League", on_delete=models.CASCADE, related_name="referee_eligibilities"
    )
    wants = models.BooleanField(
        default=True,
        help_text=_("They want to referee this league, not only can. The planner prefers these."),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["referee", "league", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["referee", "league"], name="soccer_refereeleagueelig_ref_league_uniq"
            )
        ]

    def __str__(self):
        return f"{self.referee} <-> {self.league}"

    def clean(self):
        super().clean()
        if self.referee_id is None or self.league_id is None:
            return
        if self.league.tournament_id != self.referee.tournament_id:
            raise ValidationError(
                {
                    "league": "League must belong to the referee's tournament "  # not translated
                    f"(referee tournament={self.referee.tournament_id}, "
                    f"league tournament={self.league.tournament_id})."
                }
            )


class RefereeTeamConflict(models.Model):
    """Teams this referee must not officiate."""

    referee = models.ForeignKey(Referee, on_delete=models.CASCADE, related_name="conflicts")
    team = models.ForeignKey(
        "core.Team", on_delete=models.CASCADE, related_name="referee_conflicts"
    )
    reason = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["referee", "team", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["referee", "team"], name="soccer_refereeteamconflict_ref_team_uniq"
            )
        ]

    def __str__(self):
        return f"{self.referee} cannot host {self.team}"  # not translated

    def clean(self):
        super().clean()
        if self.referee_id is None or self.team_id is None:
            return
        if self.team.league.tournament_id != self.referee.tournament_id:
            raise ValidationError(
                {
                    "team": "Team must belong to a league in the "  # not translated
                    "referee's tournament "
                    f"(referee tournament={self.referee.tournament_id}, "
                    f"team tournament={self.team.league.tournament_id})."
                }
            )


class MatchReferee(models.Model):
    """``clean()`` also runs from ``save()`` and the M2M ``pre_add`` signal.

    ``soccer.schedule.occupancy._ref_eligible_for_slot`` mirrors its rules.
    """

    class Role(models.TextChoices):
        MAIN = "main", pgettext_lazy("referee", "Main")
        ASSISTANT = "assistant", pgettext_lazy("referee", "Assistant")
        RESERVE = "reserve", pgettext_lazy("referee", "Reserve")

    match = models.ForeignKey(Match, on_delete=models.CASCADE, related_name="match_referees")
    referee = models.ForeignKey(Referee, on_delete=models.PROTECT, related_name="match_assignments")
    role = models.CharField(max_length=16, choices=Role.choices, default=Role.MAIN)
    assigned_at = models.DateTimeField(auto_now_add=True)
    pinned = models.BooleanField(
        default=False,
        help_text=_(
            "A pinned assignment is kept by the referee planner, even when it re-plans. "
            "Assignments made by hand are pinned."
        ),
    )

    class Meta:
        # ``role`` is deliberately not in the ordering: alphabetical role order is misleading.
        ordering = ["match", "referee_id"]
        constraints = [
            models.UniqueConstraint(
                fields=["match", "referee"], name="soccer_matchreferee_match_ref_uniq"
            ),
            models.CheckConstraint(
                condition=models.Q(role__in=["main", "assistant", "reserve"]),
                name="soccer_matchreferee_role_valid",
            ),
        ]

    def __str__(self):
        return f"{self.referee} @ {self.match} ({self.role})"

    def save(self, *args, **kwargs):
        missing = {
            f: "This field is required."  # not translated
            for f in ("match", "referee")
            if getattr(self, f"{f}_id") is None
        }
        if missing:
            raise ValidationError(missing)
        self.clean()
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        if problem := self._first_problem():
            field, message = problem
            raise ValidationError({field: message})

    def _first_problem(self) -> tuple[str, str] | None:
        """In English: no page shows these, they stop a wrong write in the code."""
        if self.match_id is None or self.referee_id is None:
            return None
        match, referee = self.match, self.referee
        assign = "before a referee can be assigned."  # not translated
        if match.scheduled_start is None:
            text = "Match must be scheduled (scheduled_start set)"  # not translated
            return "match", f"{text} {assign}"
        if dj_timezone.is_naive(match.scheduled_start):
            text = "Match scheduled_start must be a timezone-aware datetime"  # not translated
            return "match", f"{text} {assign}"
        if match.is_bye:
            return "match", "Cannot assign a referee to a bye match."  # not translated
        if not referee.active:
            return "referee", "Referee is not active and cannot be assigned."  # not translated
        match_tournament_id = match.stage.league.tournament_id
        if match_tournament_id != referee.tournament_id:
            return "referee", (
                "Referee and match must belong to the same tournament "  # not translated
                f"(referee tournament={referee.tournament_id}, "
                f"match tournament={match_tournament_id})."
            )
        if not has_covering_availability(referee, match):
            from soccer.schedule.timing import effective_match_duration

            end = match.scheduled_start + effective_match_duration(match)
            return "referee", (
                "Referee has no availability window covering this match "  # not translated
                f"[{match.scheduled_start} .. {end}]."
            )
        if not referee.league_eligibilities.filter(league_id=match.stage.league_id).exists():
            league = match.stage.league
            return "referee", (
                "Referee is not eligible to officiate "  # not translated
                f"this league ({league})."
            )
        if conflict := team_conflict_message(referee, match):
            return "referee", conflict
        return None


def has_covering_availability(referee, match) -> bool:
    """True if one availability window spans the whole (scheduled) match."""
    from soccer.schedule.timing import effective_match_duration

    end = match.scheduled_start + effective_match_duration(match)
    return referee.person.availability.filter(
        starts_at__lte=match.scheduled_start, ends_at__gte=end
    ).exists()


def conflict_of_interest_label(match, conflicted) -> str | None:
    """The one wording of the conflict rule; see :func:`soccer.referees.conflicts.label`."""
    from soccer.referees.conflicts import label

    return label(match, conflicted)


def team_conflict_message(referee, match) -> str | None:
    """Why ``referee`` may not take ``match`` (recorded, same organization or same region)."""
    from soccer.referees.conflicts import conflict_map

    team_ids = [tid for tid in (match.home_team_id, match.away_team_id) if tid is not None]
    found = conflict_map(
        [referee.pk], team_ids, tournament_id=match.stage.league.tournament_id
    ).get(referee.pk, {})
    label = conflict_of_interest_label(match, found)
    return f"Referee has a {label}." if label else None  # not translated


@receiver(m2m_changed, sender=MatchReferee)
def _validate_matchreferee_m2m_add(sender, instance, action, pk_set, reverse, **kwargs):
    """``match.referees.add`` / ``referee.matches.add`` bypass ``save()``; validate here."""
    if action != "pre_add" or not pk_set:
        return
    if reverse:
        for m in Match.objects.filter(pk__in=pk_set).select_related("stage__league"):
            MatchReferee(match=m, referee=instance).clean()
    else:
        for r in Referee.objects.filter(pk__in=pk_set):
            MatchReferee(match=instance, referee=r).clean()


@receiver(m2m_changed, sender=MatchReferee)
def _log_matchreferee_m2m_add(sender, instance, action, pk_set, reverse, **kwargs):
    """The add writes its rows with ``bulk_create``, which skips auditlog: log each one.

    Removes need nothing: they delete the rows one by one, with signals.
    """
    if action != "post_add" or not pk_set:
        return
    rows = (
        MatchReferee.objects.filter(referee=instance, match_id__in=pk_set)
        if reverse
        else MatchReferee.objects.filter(match=instance, referee_id__in=pk_set)
    )
    log_bulk(not_yet_logged(rows), action=LogEntry.Action.CREATE, changes_for=created_changes)
