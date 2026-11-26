"""Referees, their availability / eligibility / conflicts, and match assignments."""

import datetime
import zoneinfo
from decimal import Decimal

from auditlog.models import LogEntry
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import (
    MaxLengthValidator,
    MaxValueValidator,
    MinValueValidator,
)
from django.db import models
from django.db.models.functions import Lower
from django.db.models.signals import m2m_changed
from django.dispatch import receiver
from django.utils import timezone as dj_timezone

from core.activity.audit import created_changes, log_bulk, not_yet_logged
from core.affiliation import home_region, validate_organizations, validate_regions
from soccer.models.match import Match

#: The default "experienced" level. The live value is per tournament: ``soccer.referees.experience``.
EXPERIENCED_LEVEL = Decimal("3.0")
#: 4.0 and up counts as very experienced (#382). A constant for now, to be tuned on real events.
VERY_EXPERIENCED_LEVEL = Decimal("4.0")


def format_window(start: datetime.datetime, end: datetime.datetime, tz) -> str:
    """``start``-``end`` on ``tz``'s wall clock; the end date shows only when the day differs."""
    start, end = start.astimezone(tz), end.astimezone(tz)
    if start.date() == end.date():
        return f"{start:%Y-%m-%d %H:%M}-{end:%H:%M}"
    return f"{start:%Y-%m-%d %H:%M} - {end:%Y-%m-%d %H:%M}"


class Referee(models.Model):
    """``notes`` is host-only free text; keep it out of list/search views."""

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="referees"
    )
    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)
    active = models.BooleanField(default=True)
    experience_level = models.DecimalField(
        max_digits=3,
        decimal_places=1,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("5"))],
        help_text=(
            "0–5, decimals allowed; the tournament's experienced level (3.0 unless an organizer "  # noqa: RUF001
            "changed it) or more counts as experienced"
        ),
    )
    past_events = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        verbose_name="Past tournaments refereed",
        help_text="How many tournaments this person has refereed before. For information only.",
    )
    organizations = models.JSONField(
        default=list,
        blank=True,
        validators=[validate_organizations],
        verbose_name="Organizations / schools",
        help_text=(
            "Schools or clubs this person belongs to (several allowed). Staff only, "
            "never shown publicly."
        ),
    )
    regions = models.JSONField(
        default=list,
        blank=True,
        validators=[validate_regions],
        help_text=(
            "This person's RCJ regions, home region first (several allowed). Staff only, "
            "never shown publicly."
        ),
    )
    notes = models.TextField(
        blank=True,
        default="",
        max_length=1000,
        validators=[MaxLengthValidator(1000)],
        help_text=(
            "Internal notes for organizers. Don't enter ID or passport numbers, "
            "health or emergency-contact data."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    login_email = models.EmailField(
        blank=True,
        default="",
        help_text=(
            "Email the referee signs in with. The account is linked (``user``) when "
            "they first sign in with it; an existing account is linked at once."
        ),
    )
    login_roles = models.JSONField(
        null=True,
        blank=True,
        default=None,
        help_text=(
            "Staff role keys an organizer ticked for this person; granted when the sign-in email "
            "links to an account. Empty (null) means the tournament's default roles."
        ),
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="referee_records",
        help_text=(
            "Sign-in account for this referee, used to show them their own "
            "match schedule. Optional; linked from ``login_email`` at first sign-in."
        ),
    )

    class Meta:
        # nulls_last pinned explicitly so SQLite and PostgreSQL order alike.
        ordering = [
            models.F("experience_level").desc(nulls_last=True),
            "last_name",
            "first_name",
            "id",
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(experience_level__isnull=True)
                | models.Q(experience_level__gte=0, experience_level__lte=5),
                name="referee_experience_level_0_to_5",
            ),
            models.UniqueConstraint(
                fields=["tournament", "user"],
                condition=models.Q(user__isnull=False),
                name="referee_one_account_per_tournament",
            ),
            # link_referees links one referee per login and skips the rest, so two
            # referees in a tournament must not share a login email (any case).
            models.UniqueConstraint(
                models.F("tournament"),
                Lower("login_email"),
                condition=~models.Q(login_email=""),
                name="referee_one_login_email_per_tournament",
            ),
        ]

    def __str__(self):
        return f"{self.last_name}, {self.first_name}"

    @property
    def home_region(self) -> str:
        """The first listed region, used for grouping and counting ("" when none)."""
        return home_region(self.regions)

    @property
    def is_experienced(self) -> bool:
        from soccer.referees.experience import is_experienced

        return is_experienced(self.experience_level, self.tournament)


class RefereeAvailability(models.Model):
    """Aware-datetime window; must overlap the tournament's dates (partial overlap is fine)."""

    referee = models.ForeignKey(Referee, on_delete=models.CASCADE, related_name="availability")
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["referee", "starts_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_at__gt=models.F("starts_at")),
                name="soccer_refereeavail_ends_after_start",
            )
        ]

    def __str__(self):
        # Rows read from the database carry UTC; show the tournament's wall clock, as the
        # import and the Activity log do.
        tz = zoneinfo.ZoneInfo(self.referee.tournament.timezone)
        return f"{self.referee} {format_window(self.starts_at, self.ends_at, tz)}"

    def clean(self):
        super().clean()
        if self.referee_id is None or self.starts_at is None or self.ends_at is None:
            return
        naive = {
            f: f"{f} must be a timezone-aware datetime."
            for f in ("starts_at", "ends_at")
            if dj_timezone.is_naive(getattr(self, f))
        }
        if naive:
            raise ValidationError(naive)

        check_window_in_tournament(self.referee.tournament, self.starts_at, self.ends_at)


def check_window_in_tournament(tournament, starts_at, ends_at) -> None:
    """Raise ``ValidationError`` unless the window overlaps the tournament's dates."""
    t = tournament
    try:
        tz = zoneinfo.ZoneInfo(t.timezone)
    except zoneinfo.ZoneInfoNotFoundError as exc:
        raise ValidationError(
            f"Tournament timezone {t.timezone!r} is not a valid "
            "IANA zone; cannot evaluate availability window."
        ) from exc
    window_start = datetime.datetime.combine(t.start_date, datetime.time(), tzinfo=tz)
    window_end = datetime.datetime.combine(
        t.end_date + datetime.timedelta(days=1), datetime.time(), tzinfo=tz
    )
    if ends_at <= window_start or starts_at >= window_end:
        raise ValidationError(
            {
                "starts_at": "Availability window is fully outside the tournament's "
                f"date range [{t.start_date} .. {t.end_date}] ({t.timezone})."
            }
        )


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
        help_text="They want to referee this league, not only can. The planner prefers these.",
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
                    "league": "League must belong to the referee's tournament "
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
        return f"{self.referee} cannot host {self.team}"

    def clean(self):
        super().clean()
        if self.referee_id is None or self.team_id is None:
            return
        if self.team.league.tournament_id != self.referee.tournament_id:
            raise ValidationError(
                {
                    "team": "Team must belong to a league in the referee's tournament "
                    f"(referee tournament={self.referee.tournament_id}, "
                    f"team tournament={self.team.league.tournament_id})."
                }
            )


class MatchReferee(models.Model):
    """``clean()`` also runs from ``save()`` and the M2M ``pre_add`` signal.

    ``soccer.schedule.autoplace._ref_eligible_for_slot`` mirrors its rules.
    """

    class Role(models.TextChoices):
        MAIN = "main", "Main"
        ASSISTANT = "assistant", "Assistant"
        RESERVE = "reserve", "Reserve"

    match = models.ForeignKey(Match, on_delete=models.CASCADE, related_name="match_referees")
    referee = models.ForeignKey(Referee, on_delete=models.PROTECT, related_name="match_assignments")
    role = models.CharField(max_length=16, choices=Role.choices, default=Role.MAIN)
    assigned_at = models.DateTimeField(auto_now_add=True)
    pinned = models.BooleanField(
        default=False,
        help_text=(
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
            f: "This field is required."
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
        if self.match_id is None or self.referee_id is None:
            return None
        match, referee = self.match, self.referee
        assign = "before a referee can be assigned."
        if match.scheduled_start is None:
            return "match", f"Match must be scheduled (scheduled_start set) {assign}"
        if dj_timezone.is_naive(match.scheduled_start):
            return "match", f"Match scheduled_start must be a timezone-aware datetime {assign}"
        if match.is_bye:
            return "match", "Cannot assign a referee to a bye match."
        if not referee.active:
            return "referee", "Referee is not active and cannot be assigned."
        match_tournament_id = match.stage.league.tournament_id
        if match_tournament_id != referee.tournament_id:
            return "referee", (
                "Referee and match must belong to the same tournament "
                f"(referee tournament={referee.tournament_id}, "
                f"match tournament={match_tournament_id})."
            )
        if not has_covering_availability(referee, match):
            from soccer.schedule.autoplace import effective_match_duration

            end = match.scheduled_start + effective_match_duration(match)
            return "referee", (
                "Referee has no availability window covering this match "
                f"[{match.scheduled_start} .. {end}]."
            )
        if not referee.league_eligibilities.filter(league_id=match.stage.league_id).exists():
            league = match.stage.league
            return "referee", f"Referee is not eligible to officiate this league ({league})."
        if conflict := team_conflict_message(referee, match):
            return "referee", conflict
        return None


def has_covering_availability(referee, match) -> bool:
    """True if one availability window spans the whole (scheduled) match."""
    from soccer.schedule.autoplace import effective_match_duration

    end = match.scheduled_start + effective_match_duration(match)
    return referee.availability.filter(
        starts_at__lte=match.scheduled_start, ends_at__gte=end
    ).exists()


def conflict_of_interest_label(match, conflicted) -> str | None:
    """The one wording of the conflict rule; see :func:`soccer.referees.conflicts.label`."""
    from soccer.referees.conflicts import label

    return label(match, conflicted)


def fill_availability_from_time_window(
    referee, leagues, *, actor=None
) -> list[RefereeAvailability]:
    """Give ``referee`` one availability window per tournament day from the daily hours.

    The window runs from the earliest start to the latest end of the chosen
    ``leagues``' time windows (each a league's own, else the tournament's), or is
    the tournament's own window when no leagues are chosen. Nothing is created
    when no window is set. Days on which the referee already has an overlapping
    window are skipped, so running it again adds nothing. Call it inside the
    caller's transaction. The rows are logged (``bulk_create`` skips auditlog's signals).
    """
    tournament = referee.tournament
    leagues = list(leagues)
    sources = (
        [league.time_window() for league in leagues] if leagues else [tournament.time_window()]
    )
    windows = [window for window in sources if window is not None]
    if not windows:
        return []
    starts_at = min(window.starts_at for window in windows)
    ends_at = max(window.ends_at for window in windows)
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    taken = list(referee.availability.values_list("starts_at", "ends_at"))
    new = []
    for offset in range((tournament.end_date - tournament.start_date).days + 1):
        day = tournament.start_date + datetime.timedelta(days=offset)
        start = datetime.datetime.combine(day, starts_at, tzinfo=tz)
        end = datetime.datetime.combine(day, ends_at, tzinfo=tz)
        if any(s < end and e > start for s, e in taken):
            continue
        new.append(RefereeAvailability(referee=referee, starts_at=start, ends_at=end))
    created = RefereeAvailability.objects.bulk_create(new)
    log_bulk(created, action=LogEntry.Action.CREATE, actor=actor, changes_for=created_changes)
    return created


def team_conflict_message(referee, match) -> str | None:
    """Why ``referee`` may not take ``match`` (recorded, same organization or same region)."""
    from soccer.referees.conflicts import conflict_map

    team_ids = [tid for tid in (match.home_team_id, match.away_team_id) if tid is not None]
    found = conflict_map(
        [referee.pk], team_ids, tournament_id=match.stage.league.tournament_id
    ).get(referee.pk, {})
    label = conflict_of_interest_label(match, found)
    return f"Referee has a {label}." if label else None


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
