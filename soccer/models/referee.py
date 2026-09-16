"""Referees, their availability / eligibility / conflicts, and match assignments."""

import datetime
import zoneinfo

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import (
    MaxLengthValidator,
    MinValueValidator,
)
from django.db import models
from django.db.models.signals import m2m_changed
from django.dispatch import receiver

from soccer.models.match import Match


class Referee(models.Model):
    """Tournament-scoped referee. ``notes`` is host-only PII-adjacent
    free-text (spec §14) — excluded from ``list_display`` and
    ``search_fields`` and gated from non-hosts by
    ``RefereeAdmin.get_fields``.

    The 1000-char ``notes`` ceiling is advisory: ``TextField`` has no
    DB length limit and ``MaxLengthValidator`` fires only through
    ``full_clean()``. Bulk paths (`.update()`, raw SQL) bypass it —
    same escape-hatch posture as ``SoccerStageConfig.save``.
    """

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
        # NULLs-last ordering is pinned via F().asc(nulls_last=True) so
        # SQLite (default NULLs-first) and PostgreSQL (default NULLs-last)
        # render the changelist identically. Tie-breaks fall through to
        # last_name, first_name, id so display is deterministic.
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
    """One availability window for a referee (timezone-aware datetimes).

    Unlike ``VenueAvailability`` (date + naive times), referee windows
    are stored as aware datetimes because the auto-placement algorithm
    (#26) operates on absolute instants, not local wall-clock times.
    ``clean()`` rejects windows that fall fully outside the owning
    tournament's date range (interpreted in ``tournament.timezone``) —
    partial overlaps are allowed.
    """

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
        # No speculative indexes here. The auto-placement query in #26 is
        # ``WHERE referee=? AND starts_at<=T AND ends_at>T`` — a
        # ``(referee, starts_at)`` index wouldn't cover the ``ends_at``
        # range predicate, and the right shape won't be clear until we
        # have the query plan in hand. Django's auto-created FK index on
        # ``referee_id`` already covers the point-lookup path used today.

    def __str__(self):
        return f"{self.referee} {self.starts_at:%Y-%m-%d %H:%M}-{self.ends_at:%H:%M}"

    def clean(self):
        """Envelope: ``[start_date 00:00 local, end_date+1 00:00 local)``.
        Partial overlaps pass (so a 22:00 "night-before arrival" window
        straddling the start boundary is valid); fully-outside windows
        are rejected.
        """
        super().clean()
        if self.referee_id is None or self.starts_at is None or self.ends_at is None:
            return

        # Naive datetimes will raise TypeError below when compared with the
        # aware window boundaries, leaking an opaque stdlib exception. Under
        # USE_TZ=True admin forms always hand us aware datetimes, but imports,
        # fixtures, or a future API endpoint might not. Use
        # `django.utils.timezone.is_naive` which is the canonical check —
        # handles `tzinfo is None` AND the edge case of a custom `tzinfo`
        # whose `utcoffset()` returns None.
        from django.utils import timezone as dj_timezone

        naive_fields = {}
        if dj_timezone.is_naive(self.starts_at):
            naive_fields["starts_at"] = "starts_at must be a timezone-aware datetime."
        if dj_timezone.is_naive(self.ends_at):
            naive_fields["ends_at"] = "ends_at must be a timezone-aware datetime."
        if naive_fields:
            raise ValidationError(naive_fields)

        t = self.referee.tournament
        try:
            tz = zoneinfo.ZoneInfo(t.timezone)
        except zoneinfo.ZoneInfoNotFoundError as exc:
            # Surface a data-layer error as a user-friendly ValidationError
            # rather than leaking an opaque stdlib exception out of clean().
            # Tournament.timezone is validated on input, but tzdata updates
            # can drop zones or imports/fixtures can bypass full_clean().
            raise ValidationError(
                {
                    "__all__": (
                        f"Tournament timezone {t.timezone!r} is not a valid "
                        f"IANA zone; cannot evaluate availability window."
                    )
                }
            ) from exc
        window_start_local = datetime.datetime.combine(t.start_date, datetime.time(0, 0), tzinfo=tz)
        window_end_local = datetime.datetime.combine(
            t.end_date + datetime.timedelta(days=1), datetime.time(0, 0), tzinfo=tz
        )
        if self.ends_at <= window_start_local or self.starts_at >= window_end_local:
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
    """Which leagues within the referee's tournament this referee may
    officiate. Enforcement at assignment time lives in #18."""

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
        """Cross-tournament invariant: league must belong to referee's
        tournament. Python-only per spec design doc Q1."""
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
    """Teams this referee must not officiate ("cannot host"). Reason is
    optional free text — the auto-placement algorithm (#26) reads only
    (referee, team); the reason exists for host bookkeeping."""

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
        """Cross-tournament invariant: team must belong to a league in
        the referee's tournament."""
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
    """Through-model binding a :class:`Referee` to a :class:`Match` with
    a role (main / assistant / reserve).

    The acceptance check pinned by issue #18 runs in :meth:`clean` and
    is re-invoked from :meth:`save` so admin forms, factory-built rows,
    and the auto-placement bulk path (#26) all see the same validation.
    Seven branches are enforced — the four in the spec plus three that
    follow from the surrounding referee family:

    1. Match must have a timezone-aware ``scheduled_start`` (no coherent
       availability check without a time-in-hand; naive datetimes are
       rejected to match the guard on :class:`RefereeAvailability`).
    2. Match must not be a bye (byes are auto-completed 10:0 with no
       on-field play, so officials are nonsensical).
    3. Referee must be ``active`` (honours the on-Referee flag that
       hosts toggle when a referee withdraws mid-tournament).
    4. Referee and match must belong to the same tournament (mirrors
       the cross-tournament guards on :class:`RefereeLeagueEligibility`
       and :class:`RefereeTeamConflict`).
    5. Referee must have a :class:`RefereeAvailability` window covering
       ``[scheduled_start, scheduled_start + effective_duration)``.
    6. Referee must have a :class:`RefereeLeagueEligibility` row for
       ``match.stage.league``.
    7. Neither team may appear in :class:`RefereeTeamConflict` for this
       referee; both conflicted sides are reported together when the
       referee clashes with home AND away.

    ``effective_duration`` is ``match.duration`` when set, otherwise
    the 25-minute ``ScheduleTemplate.default_match_duration`` default
    from spec §5.2. The full fallback chain (match → league override →
    template) will be wired once those models land.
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
        # ``role`` deliberately absent from the ordering: sorting the
        # CharField alphabetically gives (assistant, main, reserve),
        # which is actively misleading (main is the primary official,
        # not the second one). Admin/view callers that care about role
        # order should sort explicitly — usually via a Case/When in the
        # rendering layer.
        ordering = ["match", "referee_id"]
        constraints = [
            models.UniqueConstraint(
                fields=["match", "referee"],
                name="soccer_matchreferee_match_ref_uniq",
            ),
            # DB-level guard against raw-API role corruption. Django's
            # TextChoices are enforced by form validators, but ``save()``
            # calls ``clean()`` (not ``full_clean()``) so a programmatic
            # caller passing ``role="umpire"`` would persist. Matches the
            # ``Match.status`` check constraint posture: the enumerated
            # set is pinned here, and a regression test in
            # ``test_matchreferee_models`` pins it to ``Role.values``.
            models.CheckConstraint(
                condition=models.Q(role__in=["main", "assistant", "reserve"]),
                name="soccer_matchreferee_role_valid",
            ),
        ]

    def __str__(self):
        return f"{self.referee} @ {self.match} ({self.role})"

    def save(self, *args, **kwargs):
        # clean() is defensive against unsaved ModelForm instances with
        # partial FKs, but save() is the persistence boundary — at that
        # point both FKs must be bound or we would silently skip every
        # branch and let the DB raise an opaque IntegrityError.
        missing = {}
        if self.match_id is None:
            missing["match"] = "This field is required."
        if self.referee_id is None:
            missing["referee"] = "This field is required."
        if missing:
            raise ValidationError(missing)
        self.clean()
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        if self.match_id is None or self.referee_id is None:
            return

        match = self.match
        referee = self.referee

        # Branch 1: match must be scheduled.
        if match.scheduled_start is None:
            raise ValidationError(
                {
                    "match": (
                        "Match must be scheduled (scheduled_start set) "
                        "before a referee can be assigned."
                    )
                }
            )

        # Belt-and-suspenders against naive datetimes leaking in via
        # imports/fixtures/future API paths. Django's USE_TZ=True keeps
        # the admin-form path aware, but mirror the explicit guard we
        # added to RefereeAvailability.clean (commit 0c75914).
        from django.utils import timezone as dj_timezone

        if dj_timezone.is_naive(match.scheduled_start):
            raise ValidationError(
                {
                    "match": (
                        "Match scheduled_start must be a timezone-aware "
                        "datetime before a referee can be assigned."
                    )
                }
            )

        # Branch 2: bye matches do not get officials.
        if match.is_bye:
            raise ValidationError({"match": "Cannot assign a referee to a bye match."})

        # Branch 3: referee must be active. The `active` flag is the
        # documented "retired / unavailable for the rest of this
        # tournament" switch — honouring it here is what makes it more
        # than a decorative column.
        if not referee.active:
            raise ValidationError({"referee": "Referee is not active and cannot be assigned."})

        # Branch 4: cross-tournament invariant. Resolve via stage→league→
        # tournament rather than trusting an unbound related object.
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

        # Branch 5: availability window covers the match span. Use
        # ``is None`` rather than truthiness — ``timedelta(0)`` is
        # falsy and would otherwise silently promote a zero-duration
        # match to the 25-minute default, masking the bad data.
        from soccer.scheduling import effective_match_duration

        effective_duration = effective_match_duration(match)
        match_end = match.scheduled_start + effective_duration
        covering = RefereeAvailability.objects.filter(
            referee=referee,
            starts_at__lte=match.scheduled_start,
            ends_at__gte=match_end,
        ).exists()
        if not covering:
            raise ValidationError(
                {
                    "referee": (
                        "Referee has no availability window covering this match "
                        f"[{match.scheduled_start} .. {match_end}]."
                    )
                }
            )

        # Branch 6: league eligibility.
        eligible = RefereeLeagueEligibility.objects.filter(
            referee=referee,
            league_id=match.stage.league_id,
        ).exists()
        if not eligible:
            raise ValidationError(
                {
                    "referee": (
                        f"Referee is not eligible to officiate this league ({match.stage.league})."
                    )
                }
            )

        # Branch 7: team conflicts. Report both sides when the referee
        # is conflicted on home AND away — silent single-side reporting
        # would force a second round-trip through the form.
        team_ids = [tid for tid in (match.home_team_id, match.away_team_id) if tid is not None]
        if team_ids:
            conflicted_team_ids = set(
                RefereeTeamConflict.objects.filter(
                    referee=referee, team_id__in=team_ids
                ).values_list("team_id", flat=True)
            )
            if conflicted_team_ids:
                sides = []
                if match.home_team_id in conflicted_team_ids:
                    sides.append("home")
                if match.away_team_id in conflicted_team_ids:
                    sides.append("away")
                sides_text = " and ".join(sides)
                suffix = "s" if len(sides) > 1 else ""
                raise ValidationError(
                    {"referee": (f"Referee has a conflict with the {sides_text} team{suffix}.")}
                )


# ---------------------------------------------------------------------------
# MatchReferee M2M manager-path guard
# ---------------------------------------------------------------------------
#
# Django's forward/reverse M2M managers (``match.referees.add(...)``,
# ``referee.matches.add(...)``, and their ``.set`` / ``.create`` cousins)
# persist through rows via ``through._default_manager.bulk_create`` — a
# path that sidesteps both ``MatchReferee.save`` and ``MatchReferee.clean``.
# Without this signal a caller could silently write an assignment for an
# unscheduled match, a bye, an inactive or ineligible referee, or a
# conflicted team. The ``m2m_changed`` ``pre_add`` hook fires BEFORE the
# bulk_create, so raising here aborts the write.
#
# Raw through-table writes (``MatchReferee.objects.bulk_create``,
# ``QuerySet.update``, raw SQL) still bypass both this signal and
# ``clean()`` — that remains an operator-owned escape hatch, mirroring
# ``SoccerStageConfig.save`` and the rest of the referee family.


@receiver(m2m_changed, sender=MatchReferee)
def _validate_matchreferee_m2m_add(sender, instance, action, pk_set, reverse, **kwargs):
    """Run :meth:`MatchReferee.clean` on every proposed through-row on
    the forward/reverse manager path.

    Forward: ``match.referees.add(ref, ...)`` — instance is a Match,
    pk_set contains Referee pks, ``reverse`` is False.

    Reverse: ``referee.matches.add(match, ...)`` — instance is a
    Referee, pk_set contains Match pks, ``reverse`` is True.

    ``.set()`` cousins fire both ``pre_remove`` and ``pre_add``; only
    the ``pre_add`` pass can introduce invalid rows, so the other
    actions are passthroughs.
    """
    if action != "pre_add" or not pk_set:
        return
    if reverse:
        # instance is Referee; pk_set is Match pks.
        matches = Match.objects.filter(pk__in=pk_set).select_related("stage__league")
        for m in matches:
            MatchReferee(match=m, referee=instance).clean()
    else:
        # instance is Match; pk_set is Referee pks.
        referees = Referee.objects.filter(pk__in=pk_set)
        for r in referees:
            MatchReferee(match=instance, referee=r).clean()
