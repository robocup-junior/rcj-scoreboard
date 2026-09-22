"""Referees, their availability / eligibility / conflicts, and match assignments."""

import datetime
import zoneinfo

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxLengthValidator, MinValueValidator
from django.db import models
from django.db.models.signals import m2m_changed
from django.dispatch import receiver
from django.utils import timezone as dj_timezone

from soccer.models.match import Match


class Referee(models.Model):
    """``notes`` is host-only free text; keep it out of list/search views."""

    tournament = models.ForeignKey(
        "core.Tournament",
        on_delete=models.CASCADE,
        related_name="referees",
    )
    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)
    active = models.BooleanField(default=True)
    position = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
        help_text="Seniority ranking for display ordering (ties allowed).",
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
    created_at = models.DateTimeField(auto_now_add=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="referee_records",
        help_text=(
            "Login account for this referee, used to show them their own "
            "match schedule. Optional; set by linking an email on the form."
        ),
    )

    class Meta:
        # nulls_last pinned explicitly so SQLite and PostgreSQL order alike.
        ordering = [
            models.F("position").asc(nulls_last=True),
            "last_name",
            "first_name",
            "id",
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "user"],
                condition=models.Q(user__isnull=False),
                name="referee_one_account_per_tournament",
            ),
        ]

    def __str__(self):
        return f"{self.last_name}, {self.first_name}"


class RefereeAvailability(models.Model):
    """Aware-datetime window; must overlap the tournament's dates (partial overlap is fine)."""

    referee = models.ForeignKey(
        Referee,
        on_delete=models.CASCADE,
        related_name="availability",
    )
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["referee", "starts_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_at__gt=models.F("starts_at")),
                name="soccer_refereeavail_ends_after_start",
            ),
        ]

    def __str__(self):
        return f"{self.referee} {self.starts_at:%Y-%m-%d %H:%M}-{self.ends_at:%H:%M}"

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

        t = self.referee.tournament
        try:
            tz = zoneinfo.ZoneInfo(t.timezone)
        except zoneinfo.ZoneInfoNotFoundError as exc:
            raise ValidationError(
                {
                    "__all__": (
                        f"Tournament timezone {t.timezone!r} is not a valid "
                        f"IANA zone; cannot evaluate availability window."
                    )
                }
            ) from exc
        window_start = datetime.datetime.combine(t.start_date, datetime.time(0, 0), tzinfo=tz)
        window_end = datetime.datetime.combine(
            t.end_date + datetime.timedelta(days=1), datetime.time(0, 0), tzinfo=tz
        )
        if self.ends_at <= window_start or self.starts_at >= window_end:
            raise ValidationError(
                {
                    "starts_at": (
                        "Availability window is fully outside the tournament's "
                        f"date range [{t.start_date} .. {t.end_date}] "
                        f"({t.timezone})."
                    )
                }
            )


class RefereeLeagueEligibility(models.Model):
    referee = models.ForeignKey(
        Referee,
        on_delete=models.CASCADE,
        related_name="league_eligibilities",
    )
    league = models.ForeignKey(
        "core.League",
        on_delete=models.CASCADE,
        related_name="referee_eligibilities",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["referee", "league", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["referee", "league"],
                name="soccer_refereeleagueelig_ref_league_uniq",
            ),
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
                    "league": (
                        "League must belong to the referee's tournament "
                        f"(referee tournament={self.referee.tournament_id}, "
                        f"league tournament={self.league.tournament_id})."
                    )
                }
            )


class RefereeTeamConflict(models.Model):
    """Teams this referee must not officiate."""

    referee = models.ForeignKey(
        Referee,
        on_delete=models.CASCADE,
        related_name="conflicts",
    )
    team = models.ForeignKey(
        "core.Team",
        on_delete=models.CASCADE,
        related_name="referee_conflicts",
    )
    reason = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["referee", "team", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["referee", "team"],
                name="soccer_refereeteamconflict_ref_team_uniq",
            ),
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
                    "team": (
                        "Team must belong to a league in the referee's "
                        f"tournament (referee tournament="
                        f"{self.referee.tournament_id}, team tournament="
                        f"{self.team.league.tournament_id})."
                    )
                }
            )


class MatchReferee(models.Model):
    """Referee <-> Match assignment with a role.

    ``clean()`` (also run from ``save()`` and the M2M ``pre_add`` signal) requires an
    aware ``scheduled_start``, a non-bye match, an active referee in the same
    tournament with a covering availability window, league eligibility, and no
    team conflict. ``soccer.scheduling.check_referee_eligibility`` mirrors these.
    """

    class Role(models.TextChoices):
        MAIN = "main", "Main"
        ASSISTANT = "assistant", "Assistant"
        RESERVE = "reserve", "Reserve"

    match = models.ForeignKey(
        Match,
        on_delete=models.CASCADE,
        related_name="match_referees",
    )
    referee = models.ForeignKey(
        Referee,
        on_delete=models.PROTECT,
        related_name="match_assignments",
    )
    role = models.CharField(
        max_length=16,
        choices=Role.choices,
        default=Role.MAIN,
    )
    assigned_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # ``role`` is deliberately not in the ordering: alphabetical role order is misleading.
        ordering = ["match", "referee_id"]
        constraints = [
            models.UniqueConstraint(
                fields=["match", "referee"],
                name="soccer_matchreferee_match_ref_uniq",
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
        if self.match_id is None or self.referee_id is None:
            return
        from soccer.scheduling import effective_match_duration

        match, referee = self.match, self.referee

        if match.scheduled_start is None:
            raise ValidationError(
                {
                    "match": (
                        "Match must be scheduled (scheduled_start set) "
                        "before a referee can be assigned."
                    )
                }
            )
        if dj_timezone.is_naive(match.scheduled_start):
            raise ValidationError(
                {
                    "match": (
                        "Match scheduled_start must be a timezone-aware "
                        "datetime before a referee can be assigned."
                    )
                }
            )
        if match.is_bye:
            raise ValidationError({"match": "Cannot assign a referee to a bye match."})
        if not referee.active:
            raise ValidationError({"referee": "Referee is not active and cannot be assigned."})

        match_tournament_id = match.stage.league.tournament_id
        if match_tournament_id != referee.tournament_id:
            raise ValidationError(
                {
                    "referee": (
                        "Referee and match must belong to the same tournament "
                        f"(referee tournament={referee.tournament_id}, "
                        f"match tournament={match_tournament_id})."
                    )
                }
            )

        match_end = match.scheduled_start + effective_match_duration(match)
        if not RefereeAvailability.objects.filter(
            referee=referee, starts_at__lte=match.scheduled_start, ends_at__gte=match_end
        ).exists():
            raise ValidationError(
                {
                    "referee": (
                        "Referee has no availability window covering this match "
                        f"[{match.scheduled_start} .. {match_end}]."
                    )
                }
            )

        if not RefereeLeagueEligibility.objects.filter(
            referee=referee, league_id=match.stage.league_id
        ).exists():
            raise ValidationError(
                {
                    "referee": (
                        f"Referee is not eligible to officiate this league ({match.stage.league})."
                    )
                }
            )

        team_ids = [tid for tid in (match.home_team_id, match.away_team_id) if tid is not None]
        conflicted = set(
            RefereeTeamConflict.objects.filter(referee=referee, team_id__in=team_ids).values_list(
                "team_id", flat=True
            )
        )
        if conflicted:
            sides = [
                s
                for s, tid in (("home", match.home_team_id), ("away", match.away_team_id))
                if tid in conflicted
            ]
            suffix = "s" if len(sides) > 1 else ""
            raise ValidationError(
                {"referee": f"Referee has a conflict with the {' and '.join(sides)} team{suffix}."}
            )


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
