"""Per-stage configuration for soccer leagues."""

import datetime
import hashlib
import logging
import secrets
import zoneinfo

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import (
    MaxLengthValidator,
    MaxValueValidator,
    MinValueValidator,
    RegexValidator,
)
from django.db import models, transaction
from django.db.models.functions import Upper
from django.db.models.signals import m2m_changed, post_delete, post_save
from django.dispatch import receiver
from django.utils import timezone

from core.models import League, Stage, StageEntry, Team, Tournament, Venue
from soccer.inspection import MAC_PATTERN, normalize_mac

logger = logging.getLogger(__name__)

SOCCER_LEAGUE_APP = "soccer"

STAGE_TYPE_ROUND_ROBIN = "round_robin"
STAGE_TYPE_SWISS = "swiss"
STAGE_TYPE_SINGLE_ELIM = "single_elim"

_SOCCER_TYPE_FIELD = {
    STAGE_TYPE_ROUND_ROBIN: "rr_legs",
    STAGE_TYPE_SWISS: "swiss_rounds",
    STAGE_TYPE_SINGLE_ELIM: "se_bracket_size",
}

# Bounded set of single-elim bracket sizes. Powers of two up to 256 cover
# any realistic RCJ tournament. Bounded enumeration lets the DB enforce
# power-of-two cross-backend without bitwise expressions.
SUPPORTED_SE_BRACKET_SIZES = (2, 4, 8, 16, 32, 64, 128, 256)

# Berger table generator supports single- and double-round-robin only.
# rr_legs > 2 would silently collapse to 2 legs in _berger_pairings_for_group.
SUPPORTED_RR_LEGS = (1, 2)


def max_rounds_for(n):
    """Maximum Swiss rounds for N teams without forcing rematches (§7.2).

    ``N - 1`` for even N (full round-robin length); ``N`` for odd N
    (each team plays every other team AND gets exactly one bye under
    the one-bye-per-team rule). Raises ``ValueError`` for ``n < 2`` —
    Swiss is undefined below that threshold and callers should not
    receive a bogus non-negative answer.
    """
    if n < 2:
        raise ValueError(f"max_rounds_for requires n >= 2, got {n}")
    if n % 2 == 0:
        return n - 1
    return n


class SoccerStageConfig(models.Model):
    """Per-stage, per-type soccer config (OneToOne with ``core.Stage``).

    Exactly one of ``rr_legs``, ``swiss_rounds``, ``se_bracket_size`` is
    set, keyed off ``stage.stage_type``. The DB CheckConstraints enforce
    the at-most-one-set shape and per-field lower bounds; ``clean()``
    enforces the cross-table rules (stage_type match, league_app match,
    power-of-2 bracket size, Swiss feasibility, seed-source sanity).
    """

    class RRLegs(models.IntegerChoices):
        SINGLE = 1, "Single round-robin"
        DOUBLE = 2, "Double round-robin (mirror)"

    stage = models.OneToOneField(
        Stage,
        on_delete=models.CASCADE,
        related_name="soccer_config",
        limit_choices_to={"league_app": SOCCER_LEAGUE_APP},
    )
    rr_legs = models.PositiveSmallIntegerField(
        choices=RRLegs.choices,
        null=True,
        blank=True,
        help_text="Round-robin only: 1 = single, 2 = double (mirror).",
    )
    swiss_rounds = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
        help_text="Swiss only: total rounds intended.",
    )
    se_bracket_size = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(2)],
        help_text="Single-elim only: bracket size, must be a power of 2.",
    )
    seed_source_stage = models.ForeignKey(
        Stage,
        # RESTRICT (not PROTECT) so cascading deletes from a common
        # ancestor — typically a whole Tournament — succeed when both
        # the source stage and the config's target stage disappear in
        # the same operation. PROTECT would block the tournament-wide
        # delete path even though the reference is about to be swept.
        on_delete=models.RESTRICT,
        null=True,
        blank=True,
        related_name="seeds_for",
        limit_choices_to={"league_app": SOCCER_LEAGUE_APP},
        help_text="Stage whose standings seed this stage (nullable).",
    )
    num_qualifiers = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
        help_text="Top N entries advance to the next stage.",
    )
    auto_seeded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        # Order by the traversed Stage fields, not by `stage` (which
        # orders by `stage_id` — insertion order, not human-meaningful).
        ordering = ["stage__league", "stage__order"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    (
                        models.Q(rr_legs__isnull=False)
                        & models.Q(swiss_rounds__isnull=True)
                        & models.Q(se_bracket_size__isnull=True)
                    )
                    | (
                        models.Q(rr_legs__isnull=True)
                        & models.Q(swiss_rounds__isnull=False)
                        & models.Q(se_bracket_size__isnull=True)
                    )
                    | (
                        models.Q(rr_legs__isnull=True)
                        & models.Q(swiss_rounds__isnull=True)
                        & models.Q(se_bracket_size__isnull=False)
                    )
                ),
                name="soccer_stageconfig_exactly_one_type_field",
            ),
            models.CheckConstraint(
                condition=(models.Q(rr_legs__isnull=True) | models.Q(rr_legs__in=[1, 2])),
                name="soccer_stageconfig_rr_legs_valid",
            ),
            models.CheckConstraint(
                condition=(models.Q(swiss_rounds__isnull=True) | models.Q(swiss_rounds__gte=1)),
                name="soccer_stageconfig_swiss_rounds_positive",
            ),
            # Bounded power-of-two set (portable across backends and
            # safer than a bitwise expression). Keeps raw .update() /
            # .save() honest; clean() still catches over-range at the
            # Python layer with a friendlier message.
            models.CheckConstraint(
                condition=(
                    models.Q(se_bracket_size__isnull=True)
                    | models.Q(se_bracket_size__in=SUPPORTED_SE_BRACKET_SIZES)
                ),
                name="soccer_stageconfig_se_bracket_size_power_of_two",
            ),
            models.CheckConstraint(
                condition=(models.Q(num_qualifiers__isnull=True) | models.Q(num_qualifiers__gte=1)),
                name="soccer_stageconfig_num_qualifiers_positive",
            ),
        ]

    def __str__(self):
        return f"Soccer config: {self.stage}"

    def save(self, *args, **kwargs):
        """Refuse to reassign ``stage`` after the row exists.

        Swapping the OneToOne target either collides with another
        config's stage (IntegrityError) or silently strands the old
        stage's configuration. Admin freezes the field on the change
        form, but a direct ORM ``.save()`` would bypass that. ``.update()``
        still bypasses this, and intentionally so — bulk operations are
        an operator-owned escape hatch.
        """
        if self.pk is not None:
            previous_stage_id = (
                type(self)
                ._base_manager.filter(pk=self.pk)
                .values_list("stage_id", flat=True)
                .first()
            )
            if previous_stage_id is not None and previous_stage_id != self.stage_id:
                raise ValueError(
                    f"SoccerStageConfig.stage is immutable; existing pk={self.pk} "
                    f"is bound to stage_id={previous_stage_id}, refusing to reassign "
                    f"to stage_id={self.stage_id}."
                )
        super().save(*args, **kwargs)

    def clean(self):
        """Validate cross-table invariants not expressible in the DB.

        When ``stage_id`` is unset (e.g. during ModelForm validation
        before the field is populated) we skip the stage-dependent
        checks and rely on per-field range checks. A dangling
        ``stage_id`` pointing at a deleted row is *not* swallowed —
        that's data corruption, not a happy path, and surfacing it as
        ``Stage.DoesNotExist`` to the caller is more useful than
        silently passing validation.
        """
        super().clean()
        errors = {}

        stage = self.stage if self.stage_id is not None else None

        all_fields = ("rr_legs", "swiss_rounds", "se_bracket_size")
        set_fields = [f for f in all_fields if getattr(self, f) is not None]

        if stage is not None:
            if stage.league_app != SOCCER_LEAGUE_APP:
                errors["__all__"] = (
                    f"SoccerStageConfig only applies to stages with "
                    f"league_app={SOCCER_LEAGUE_APP!r}, got {stage.league_app!r}."
                )
            else:
                expected = _SOCCER_TYPE_FIELD.get(stage.stage_type)
                if expected is None:
                    errors["__all__"] = (
                        f"SoccerStageConfig does not support stage_type "
                        f"{stage.stage_type!r}; expected one of "
                        f"{sorted(_SOCCER_TYPE_FIELD)}."
                    )
                else:
                    for f in set(set_fields) - {expected}:
                        errors[f] = (
                            f"{f} must be null for stage_type="
                            f"{stage.stage_type!r}; only {expected} applies."
                        )
                    if expected not in set_fields:
                        errors[expected] = (
                            f"{expected} is required for stage_type={stage.stage_type!r}."
                        )

        if self.se_bracket_size is not None:
            n = self.se_bracket_size
            if n < 2 or (n & (n - 1)) != 0:
                errors["se_bracket_size"] = (
                    "se_bracket_size must be a power of 2 greater than or equal to 2."
                )

        if self.swiss_rounds is not None and stage is not None:
            n = stage.entries.filter(status=StageEntry.Status.ACTIVE).count()
            # Spec §7.2: Swiss requires N >= 2. For saved stages we can
            # count entries and fail closed; for unsaved stages the
            # count is meaningless and the fixture generator's own
            # feasibility check remains the authoritative gate.
            if n < 2:
                errors["swiss_rounds"] = (
                    f"A Swiss stage needs at least 2 active entries, stage has {n}."
                )
            else:
                r_max = max_rounds_for(n)
                if self.swiss_rounds > r_max:
                    errors["swiss_rounds"] = (
                        f"A Swiss stage with N={n} teams admits at most "
                        f"R_max={r_max} rounds before rematches become "
                        f"mathematically forced."
                    )

        if self.seed_source_stage_id is not None and stage is not None:
            src = self.seed_source_stage
            if src.pk == stage.pk:
                errors["seed_source_stage"] = "seed_source_stage must not be the stage itself."
            elif src.league_app != SOCCER_LEAGUE_APP:
                errors["seed_source_stage"] = (
                    f"seed_source_stage must have league_app="
                    f"{SOCCER_LEAGUE_APP!r}, got {src.league_app!r}."
                )
            elif src.league_id != stage.league_id:
                # Same-league invariant matches the typical RCJ workflow
                # (RR group → SE finals within one league). Cross-league
                # seeding would need a DAG model that does not exist
                # yet; forbid it explicitly rather than allow nonsense.
                errors["seed_source_stage"] = (
                    "seed_source_stage must belong to the same league as the stage."
                )
            elif src.order >= stage.order:
                errors["seed_source_stage"] = (
                    "seed_source_stage must come before the stage "
                    f"(source order {src.order}, target order {stage.order})."
                )

        if errors:
            raise ValidationError(errors)


class VenueAvailability(models.Model):
    """One availability window for a venue on a specific date.

    Multiple windows per (venue, date) are allowed (e.g. a morning/
    afternoon split around a lunch break). ``starts_at`` and
    ``ends_at`` are naive times interpreted in
    ``venue.tournament.timezone`` on the associated ``date`` (parent
    spec §11). Cross-midnight windows are rejected by
    ``ends_at > starts_at``; real cross-midnight cases split into two
    rows on adjacent dates.
    """

    venue = models.ForeignKey(
        "core.Venue",
        on_delete=models.CASCADE,
        related_name="availability",
    )
    date = models.DateField()
    starts_at = models.TimeField()
    ends_at = models.TimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["venue", "date", "starts_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_at__gt=models.F("starts_at")),
                name="soccer_venueavailability_ends_after_start",
            ),
        ]
        indexes = [
            models.Index(
                fields=["venue", "date"],
                name="soccer_venueavail_venue_date",
            ),
        ]

    def __str__(self):
        return f"{self.venue} {self.date} {self.starts_at}-{self.ends_at}"


# ---------------------------------------------------------------------------
# Match — spec §5.2
# ---------------------------------------------------------------------------


class Match(models.Model):
    """A single fixture within a stage.

    Carries its own result fields (no ``MatchResult`` table) — history
    lives in ``django-auditlog``. Byes are ``is_bye=True`` rows that
    share the same pipeline as regular matches; they are special-cased
    only in rendering and head-to-head tiebreak math.

    State machine (spec §5.2) and per-status invariants are enforced in
    :meth:`save` via :meth:`_validate`; the same routine also backs
    :meth:`clean` for ModelForm callers.

    The ``version`` counter is the row's optimistic-lock cookie. It
    starts at 0 on create and bumps by 1 on every ``.save()`` that
    targets an existing row. The compare-and-swap path described in
    spec §10.5 uses ``Match.objects.filter(pk=..., version=N).update(
    ..., version=F('version')+1)`` and sidesteps ``.save()`` entirely —
    that's where "atomically" lives in production.
    """

    class Status(models.TextChoices):
        SCHEDULED = "scheduled", "Scheduled"
        COMPLETED = "completed", "Completed"
        FORFEITED = "forfeited", "Forfeited"
        CANCELLED = "cancelled", "Cancelled"
        WITHDRAWN_FORFEIT = "withdrawn_forfeit", "Withdrawn forfeit"

    stage = models.ForeignKey(Stage, on_delete=models.CASCADE, related_name="matches")
    group = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Group number for multi-group round-robin stages (1, 2, ...).",
    )
    code = models.CharField(
        max_length=32,
        blank=True,
        default="",
        help_text="Auto-generated on save from league/stage/sequence if blank.",
    )
    sequence = models.PositiveIntegerField(
        help_text="Ordering within stage. Part of the unique key.",
    )

    # Home/away teams are nullable during the placeholder phase
    # (bracket pre-fill, Swiss round-by-round). PROTECT matches spec
    # §5.1: deleting a team with fixtures is refused; withdrawal is
    # the operator-level remedy.
    home_team = models.ForeignKey(
        Team,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="home_matches",
    )
    away_team = models.ForeignKey(
        Team,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="away_matches",
    )
    home_placeholder = models.CharField(max_length=100, blank=True, default="")
    away_placeholder = models.CharField(max_length=100, blank=True, default="")

    home_goals = models.PositiveIntegerField(null=True, blank=True)
    away_goals = models.PositiveIntegerField(null=True, blank=True)
    home_points = models.PositiveIntegerField(null=True, blank=True)
    away_points = models.PositiveIntegerField(null=True, blank=True)

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.SCHEDULED,
    )
    is_bye = models.BooleanField(default=False)

    scheduled_start = models.DateTimeField(null=True, blank=True)
    duration = models.DurationField(
        null=True,
        blank=True,
        help_text=(
            "Explicit duration override. When null, resolvers fall back "
            "to LeagueScheduleOverrides → ScheduleTemplate (spec §5.2)."
        ),
    )
    venue = models.ForeignKey(
        Venue,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="matches",
    )

    comment = models.TextField(blank=True, default="")
    home_confirmed = models.BooleanField(
        default=False,
        help_text="Home team agreed with the submitted result (referee app).",
    )
    away_confirmed = models.BooleanField(
        default=False,
        help_text="Away team agreed with the submitted result (referee app).",
    )
    reported_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reported_matches",
    )
    reported_at = models.DateTimeField(null=True, blank=True)

    referees = models.ManyToManyField(
        "Referee",
        through="MatchReferee",
        related_name="matches",
        blank=True,
    )

    stage_round = models.ForeignKey(
        "core.StageRound",
        null=True,
        blank=True,
        # RESTRICT (not PROTECT): rounds are durable audit objects —
        # a DIRECT StageRound.delete() must fail while matches still
        # reference it. But when a common ancestor (Stage, and hence
        # the whole Tournament via League→Stage) is deleted, the
        # cascading Match.stage sweep and the cascading StageRound.stage
        # sweep happen in the SAME collector pass. RESTRICT honours
        # that: if the same delete removes every referring row, the
        # delete succeeds. PROTECT would block the common-ancestor
        # delete outright, making Stage/Tournament deletion impossible
        # once a Swiss round existed.
        on_delete=models.RESTRICT,
        related_name="matches",
        help_text=(
            "Swiss-only (v1): which round this match belongs to. "
            "Round-robin and single-elim leave this null."
        ),
    )

    version = models.PositiveIntegerField(default=0)
    external_ref = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["stage", "sequence", "id"]
        constraints = [
            # (stage, sequence) uniqueness is the narrow DB guarantee.
            # Tournament-wide code uniqueness (spec acceptance) is
            # enforced in ``_validate`` — it would require a joined
            # field in the constraint, which Django cannot express.
            models.UniqueConstraint(
                fields=["stage", "sequence"],
                name="soccer_match_stage_sequence_uniq",
            ),
            models.UniqueConstraint(
                fields=["stage", "code"],
                name="soccer_match_stage_code_uniq",
            ),
            # Status list is pinned here because inner Meta can't see
            # sibling-inner-class names under Python's scope rules
            # (``Status.values`` would NameError). A regression test in
            # soccer.tests.test_match_models pins this list to
            # ``Match.Status.values`` so drift is caught at CI time.
            models.CheckConstraint(
                condition=models.Q(
                    status__in=[
                        "scheduled",
                        "completed",
                        "forfeited",
                        "cancelled",
                        "withdrawn_forfeit",
                    ]
                ),
                name="soccer_match_status_valid",
            ),
            # Goals + points come in matched pairs — set both or
            # neither. This is the smallest DB-level shield against
            # bulk paths (``.update()``, ``bulk_update``, raw SQL)
            # that bypass ``save()``. Finer invariants (goals
            # required on completed, cancelled forbids scores) still
            # live in Python because they depend on ``status``.
            models.CheckConstraint(
                condition=(
                    models.Q(home_goals__isnull=True, away_goals__isnull=True)
                    | models.Q(home_goals__isnull=False, away_goals__isnull=False)
                ),
                name="soccer_match_goals_paired",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(home_points__isnull=True, away_points__isnull=True)
                    | models.Q(home_points__isnull=False, away_points__isnull=False)
                ),
                name="soccer_match_points_paired",
            ),
        ]
        indexes = [
            models.Index(
                fields=["stage", "status"],
                name="soccer_match_stage_status_idx",
            ),
            models.Index(
                fields=["venue", "scheduled_start"],
                name="soccer_match_venue_start_idx",
            ),
        ]

    def __str__(self):
        return self.code or f"Match #{self.pk or '?'}"

    def save(self, *args, **kwargs):
        """Normalize, validate, then persist — see class docstring for
        the full behavioural contract.

        Order of operations:

        1. Apply auto-fills (bye canonical shape, points from goals).
        2. Normalize ``code`` so validation sees the persisted value.
        3. Validate state machine + per-status invariants + FK invariants.
        4. Bump ``version`` on update. Expand ``update_fields`` so that
           auto-filled columns are actually written — Django's default
           ``update_fields`` honours only the listed names.
        5. Delegate to ``super().save()``.
        """
        self._apply_auto_fills()
        self._normalize_code()

        errors = self._validation_errors()
        if errors:
            raise ValidationError(errors)

        if self.pk is not None:
            self.version = (self.version or 0) + 1
            kwargs = self._expand_update_fields(kwargs)

        super().save(*args, **kwargs)

    def clean(self):
        """Run the same auto-fill + code normalization + validation
        chain as save().

        save() and clean() must validate the same canonical object
        shape: otherwise a bye row supplied with ``code="LW#1:03"``
        would fail clean() against that base string while save()
        appends ``:BYE`` and succeeds (or vice versa).
        """
        super().clean()
        self._apply_auto_fills()
        self._normalize_code()
        errors = self._validation_errors()
        if errors:
            raise ValidationError(errors)

    # ------------------------------------------------------------------ helpers

    # Allowed next-states per spec §5.2. Anything not listed is blocked.
    # Same-status saves (``s → s``) are implicit in every entry so
    # `comment`/`scheduled_start` edits don't trip the guard.
    _ALLOWED_NEXT_STATUS = {
        Status.SCHEDULED: frozenset(
            {
                Status.SCHEDULED,
                Status.COMPLETED,
                Status.FORFEITED,
                Status.WITHDRAWN_FORFEIT,
                Status.CANCELLED,
            }
        ),
        # Completed → completed (amend) is the only allowed onward
        # transition; the reopen endpoint (#29) is the audited path
        # back to scheduled.
        Status.COMPLETED: frozenset({Status.COMPLETED}),
        Status.FORFEITED: frozenset({Status.FORFEITED}),
        Status.WITHDRAWN_FORFEIT: frozenset({Status.WITHDRAWN_FORFEIT}),
        Status.CANCELLED: frozenset({Status.CANCELLED}),
    }

    @classmethod
    def allowed_next_statuses(cls, current_status):
        """Return the set of statuses a match in ``current_status`` may transition to.

        Fail-soft: unknown current statuses (e.g. an enum member added
        without a map entry) return an empty frozenset. The model's
        own save() path keeps using the internal map directly for
        zero-overhead access; this is the external-caller contract.
        """
        return cls._ALLOWED_NEXT_STATUS.get(current_status, frozenset())

    # Fields that save() may auto-fill and therefore must join any
    # caller-supplied ``update_fields`` list so the writes are not
    # silently dropped. ``updated_at`` is included because Django's
    # ``auto_now`` only advances the timestamp when the field
    # participates in the save — without this, a restricted
    # ``save(update_fields=['comment'])`` would persist the version
    # bump but leave ``updated_at`` stale.
    _AUTOFILL_FIELDS = frozenset(
        {
            "code",
            "status",
            "home_goals",
            "away_goals",
            "home_points",
            "away_points",
            "version",
            "updated_at",
        }
    )

    def _has_stage(self):
        """True iff the stage FK is populated (saved or unsaved).

        ``stage_id`` is enough to short-circuit DB-bound checks; the
        descriptor access to ``self.stage.league.tournament`` would
        raise on an unsaved row with only an in-memory stage object,
        which is the exact ModelForm-validation edge case we tolerate.
        """
        return self.stage_id is not None

    def _tournament(self):
        """Resolve the owning tournament via the FK chain.

        Callers must check ``_has_stage()`` first when the row might
        still be partly unsaved — otherwise this raises a descriptor
        error, not a ValidationError.
        """
        return self.stage.league.tournament

    def _league(self):
        """Resolve the owning league via the FK chain (the scoring scope).

        Same ``_has_stage()`` precondition as ``_tournament()``."""
        return self.stage.league

    @staticmethod
    def auto_points_for(home_goals, away_goals, scheme):
        """Compute ``(home_points, away_points)`` from goals + a points scheme.

        ``scheme`` is anything exposing ``points_win``/``points_draw``/
        ``points_loss`` — a ``League.scoring()`` result (the per-league scheme,
        issue #102) or, equivalently, a ``Tournament``. Public entrypoint for
        the CAS path in ``MatchEditView.post``, which cannot call the
        instance-bound ``_auto_points`` because it operates on
        ``.filter().update()`` payloads, not a loaded ``Match`` row.
        """
        if home_goals > away_goals:
            return (scheme.points_win, scheme.points_loss)
        if home_goals < away_goals:
            return (scheme.points_loss, scheme.points_win)
        return (scheme.points_draw, scheme.points_draw)

    def _auto_points(self):
        """Instance-method wrapper used by ``save()``'s auto-fill path."""
        return self.auto_points_for(
            self.home_goals,
            self.away_goals,
            self._league().scoring(),
        )

    def _generate_code(self):
        """Return ``{abbrev}#{order}:{seq:02d}`` with ``:BYE`` suffix
        for bye rows."""
        base = f"{self.stage.league.abbrev}#{self.stage.order}:{self.sequence:02d}"
        return f"{base}:BYE" if self.is_bye else base

    def _load_previous_status(self):
        """Return the persisted ``status`` for this row, or None if the
        row is brand new.

        Not TOCTOU-safe under concurrent writes on its own. The CAS
        path described in spec §10.5 sidesteps ``.save()`` entirely
        and uses ``filter(version=N).update(...)``; inside that path
        the caller is expected to hold a ``SELECT FOR UPDATE`` on the
        row before comparing. For direct ``.save()`` calls this check
        is a soft guard that still helps admin/ad-hoc paths.
        """
        if self.pk is None:
            return None
        return type(self)._base_manager.filter(pk=self.pk).values_list("status", flat=True).first()

    def _apply_auto_fills(self):
        """Mutate self to the canonical persisted shape for its status.

        Idempotent — a second call is a no-op on an already-canonical
        row. Shared between save() and clean() so both entry points
        see the same object state.
        """
        if self.is_bye and self._has_stage():
            scheme = self._league().scoring()
            if self.status != self.Status.COMPLETED:
                self.status = self.Status.COMPLETED
            if self.home_goals is None:
                self.home_goals = scheme.bye_home_goals
            if self.away_goals is None:
                self.away_goals = 0
            if self.home_points is None:
                self.home_points = scheme.points_win
            if self.away_points is None:
                self.away_points = 0
            return
        # Completed non-bye rows get auto-points only when BOTH are
        # null so explicit host overrides survive. A half-set pair
        # falls through to the validator which rejects it.
        if (
            self.status == self.Status.COMPLETED
            and self.home_goals is not None
            and self.away_goals is not None
            and self.home_points is None
            and self.away_points is None
            and self._has_stage()
        ):
            self.home_points, self.away_points = self._auto_points()

    def _normalize_code(self):
        """Generate an empty code or append the ``:BYE`` suffix for a
        bye row whose host-supplied code missed it. Runs BEFORE
        validation so the tournament-wide uniqueness check sees the
        exact string that will hit the DB."""
        if not self._has_stage():
            return
        if not self.code:
            self.code = self._generate_code()
        elif self.is_bye and not self.code.endswith(":BYE"):
            self.code = f"{self.code}:BYE"

    def _expand_update_fields(self, kwargs):
        """If the caller passed ``update_fields=``, ensure every
        column save() may have mutated is in the list.

        Mirrors ``Tournament.save()``'s pattern. Without this a caller
        that says ``save(update_fields=['comment'])`` after a state
        transition would silently drop the new ``version``, ``code``,
        ``status``, or auto-computed points.
        """
        update_fields = kwargs.get("update_fields")
        if update_fields is None:
            return kwargs
        expanded = set(update_fields) | self._AUTOFILL_FIELDS
        new_kwargs = dict(kwargs)
        new_kwargs["update_fields"] = list(expanded)
        return new_kwargs

    # ------------------------------------------------------------------ validation

    def _validation_errors(self):
        """Return a ``{field: [message, ...]}`` dict of validation errors.

        Values are lists so multiple problems on the same field (e.g.
        two ``__all__`` checks in one validation pass) accumulate
        instead of silently overwriting each other. Django's
        ``ValidationError(dict)`` accepts lists natively.
        """
        errors: dict[str, list[str]] = {}
        self._record_state_machine_errors(errors)
        self._record_invariant_errors(errors)
        self._record_fk_invariants(errors)
        self._record_stage_round_invariants(errors)
        self._record_code_uniqueness(errors)
        return errors

    @staticmethod
    def _add_error(errors, field, message):
        """Append ``message`` under ``field`` so multiple problems on
        the same key accumulate instead of overwriting."""
        errors.setdefault(field, []).append(message)

    def _record_state_machine_errors(self, errors):
        """Reject transitions that are not on the §5.2 allowlist."""
        prev = self._load_previous_status()
        if prev is None:
            return
        allowed = self._ALLOWED_NEXT_STATUS.get(prev, frozenset())
        if self.status in allowed:
            return
        self._add_error(
            errors,
            "status",
            (
                f"Transition {prev}→{self.status} is not allowed. "
                f"Use the reopen endpoint for completed/forfeited rows; "
                f"cancelled is terminal."
            ),
        )

    def _record_invariant_errors(self, errors):
        """Enforce per-status field invariants from spec §5.2."""
        if self.is_bye:
            self._record_bye_errors(errors)
            return

        st = self.status
        if st == self.Status.SCHEDULED:
            if self._has_any_result_field():
                self._add_error(
                    errors,
                    "__all__",
                    "scheduled matches must carry no goals or points.",
                )
        elif st == self.Status.COMPLETED:
            self._record_completed_errors(errors)
        elif st == self.Status.FORFEITED:
            self._record_forfeit_errors(errors)
        elif st == self.Status.CANCELLED:
            if self._has_any_result_field():
                self._add_error(
                    errors,
                    "__all__",
                    "cancelled matches must carry no goals or points.",
                )
        elif st == self.Status.WITHDRAWN_FORFEIT:
            self._record_withdrawn_forfeit_errors(errors)

    def _has_any_result_field(self):
        return any(
            v is not None
            for v in (
                self.home_goals,
                self.away_goals,
                self.home_points,
                self.away_points,
            )
        )

    def _record_completed_errors(self, errors):
        if self.home_goals is None:
            self._add_error(errors, "home_goals", "completed requires home_goals.")
        if self.away_goals is None:
            self._add_error(errors, "away_goals", "completed requires away_goals.")
        # Partial points are neither the auto-compute path (both null)
        # nor the explicit-override path (both set). Reject them
        # before we persist a half-set result.
        if (self.home_points is None) != (self.away_points is None):
            self._add_error(
                errors,
                "__all__",
                "home_points and away_points must be set together (or both null for auto-compute).",
            )
        if self.reported_by_id is None:
            self._add_error(errors, "reported_by", "completed requires reported_by.")
        if self.reported_at is None:
            self._add_error(errors, "reported_at", "completed requires reported_at.")
        if (
            self._has_stage()
            and self.stage.stage_type == STAGE_TYPE_SINGLE_ELIM
            and self.home_goals is not None
            and self.away_goals is not None
            and self.home_goals == self.away_goals
        ):
            self._add_error(
                errors,
                "__all__",
                "Single-elim matches must have a winner; a tied score "
                "is not allowed. Record the tiebreak goals or use a "
                "forfeit/withdrawn_forfeit status.",
            )

    def _record_forfeit_errors(self, errors):
        self._record_forfeit_shape_errors(errors, "forfeited")

    def _record_withdrawn_forfeit_errors(self, errors):
        # Goals must be 0:0 — attach directly to the goal fields so
        # admin/API consumers highlight the correct inputs.
        if self.home_goals != 0:
            self._add_error(
                errors,
                "home_goals",
                "withdrawn_forfeit requires home_goals=0.",
            )
        if self.away_goals != 0:
            self._add_error(
                errors,
                "away_goals",
                "withdrawn_forfeit requires away_goals=0.",
            )
        self._record_forfeit_shape_errors(errors, "withdrawn_forfeit")

    def _record_forfeit_shape_errors(self, errors, label):
        """Shared by forfeited and withdrawn_forfeit: validate the
        (points_win:0) / (0:points_win) pair + reporter fields.

        ``label`` is the caller's status name and drives the error
        messages, so a host sees 'forfeited requires...' not
        'withdrawn_forfeit requires...' when they're editing a
        forfeit.
        """
        if not self._has_stage():
            return
        scheme = self._league().scoring()
        allowed_pairs = {(scheme.points_win, 0), (0, scheme.points_win)}
        if (self.home_points, self.away_points) not in allowed_pairs:
            self._add_error(
                errors,
                "__all__",
                f"{label} requires points {scheme.points_win}:0 or "
                f"0:{scheme.points_win}; got "
                f"{self.home_points}:{self.away_points}.",
            )
        if self.reported_by_id is None:
            self._add_error(errors, "reported_by", f"{label} requires reported_by.")
        if self.reported_at is None:
            self._add_error(errors, "reported_at", f"{label} requires reported_at.")

    def _record_bye_errors(self, errors):
        """Byes carry the canonical (completed, 10:0, points_win:0)
        shape with ``home_team`` set and ``away_team`` unset. Empty
        placeholder strings matter too — a stray 'Winner of QF1'
        leaks into schedule/standings rendering.

        Flipping an existing match TO ``is_bye=True`` while referee
        assignments are attached is refused too. ``MatchReferee.clean``
        rejects insertion on byes (#18 branch 2); without this symmetric
        guard, a host could assign referees, then flip is_bye=True and
        leave orphaned, semantically-invalid assignments on a bye row.
        """
        if not self._has_stage():
            return
        scheme = self._league().scoring()
        if self.status != self.Status.COMPLETED:
            self._add_error(errors, "is_bye", "is_bye=True requires status=completed.")
        if self.pk is not None and self.match_referees.exists():
            self._add_error(
                errors,
                "is_bye",
                (
                    "Cannot flip is_bye=True while referee assignments "
                    "exist; remove the MatchReferee rows first."
                ),
            )
        if self.home_team_id is None:
            self._add_error(errors, "home_team", "Byes must have home_team set.")
        if self.away_team_id is not None:
            self._add_error(errors, "away_team", "Byes must not have away_team set.")
        if self.home_placeholder:
            self._add_error(
                errors,
                "home_placeholder",
                "Byes must have empty home_placeholder.",
            )
        if self.away_placeholder:
            self._add_error(
                errors,
                "away_placeholder",
                "Byes must have empty away_placeholder.",
            )
        # Attach goal-shape errors directly to the goal fields so a
        # concurrent points-shape error doesn't collapse the two into
        # one ``__all__`` message.
        if self.home_goals != scheme.bye_home_goals:
            self._add_error(
                errors, "home_goals", f"Byes must have home_goals={scheme.bye_home_goals}."
            )
        if self.away_goals != 0:
            self._add_error(errors, "away_goals", "Byes must have away_goals=0.")
        if self.home_points != scheme.points_win:
            self._add_error(
                errors,
                "home_points",
                f"Byes must have home_points={scheme.points_win}.",
            )
        if self.away_points != 0:
            self._add_error(errors, "away_points", "Byes must have away_points=0.")

    def _record_fk_invariants(self, errors):
        """Enforce cross-table FK invariants:

        - home_team.league == stage.league
        - away_team.league == stage.league
        - home_team != away_team (if both set)
        - venue.tournament == stage.league.tournament
        """
        if not self._has_stage():
            return
        try:
            stage = self.stage
        except Stage.DoesNotExist:
            return
        stage_league_id = stage.league_id
        stage_tournament_id = stage.league.tournament_id

        if (
            self.home_team_id is not None
            and self.away_team_id is not None
            and self.home_team_id == self.away_team_id
        ):
            self._add_error(
                errors,
                "__all__",
                "home_team and away_team must be different teams.",
            )

        for side, team_id, team_attr in (
            ("home_team", self.home_team_id, "home_team"),
            ("away_team", self.away_team_id, "away_team"),
        ):
            if team_id is None:
                continue
            try:
                team = getattr(self, team_attr)
            except Team.DoesNotExist:
                continue
            if team.league_id != stage_league_id:
                self._add_error(
                    errors,
                    side,
                    f"{side} must belong to the stage's league.",
                )

        if self.venue_id is not None:
            try:
                venue = self.venue
            except Venue.DoesNotExist:
                venue = None
            if venue is not None and venue.tournament_id != stage_tournament_id:
                self._add_error(
                    errors,
                    "venue",
                    "venue must belong to the stage's tournament.",
                )

    def _record_stage_round_invariants(self, errors):
        """Enforce spec 2026-04-21-swiss §Match validation:

        - Swiss stage ⇒ stage_round required.
        - Non-Swiss stage ⇒ stage_round must be null.
        - stage_round.stage_id must match self.stage_id.

        Python-only (no DB CheckConstraint) because the rules cross
        ``stage.stage_type`` on a joined table. Bulk paths (``QuerySet
        .update``, raw SQL) can bypass — same operator-owned escape
        hatch as the rest of ``_validation_errors``.
        """
        if not self._has_stage():
            return
        try:
            stage = self.stage
        except Stage.DoesNotExist:
            return
        is_swiss = stage.stage_type == STAGE_TYPE_SWISS
        if is_swiss and self.stage_round_id is None:
            self._add_error(
                errors,
                "stage_round",
                "Swiss matches must reference a stage_round.",
            )
            return
        if not is_swiss and self.stage_round_id is not None:
            self._add_error(
                errors,
                "stage_round",
                (
                    f"stage_round must be null for stage_type="
                    f"{stage.stage_type!r}; only Swiss populates it."
                ),
            )
            return
        if self.stage_round_id is not None:
            try:
                round_ = self.stage_round
            except models.ObjectDoesNotExist:
                return
            if round_.stage_id != self.stage_id:
                self._add_error(
                    errors,
                    "stage_round",
                    "stage_round must belong to the same stage as the match.",
                )

    def _record_code_uniqueness(self, errors):
        """Acceptance criterion: match codes are unique within a
        tournament. The DB constraints only cover (stage, code) and
        (stage, sequence); a Python check plugs the cross-stage gap
        for ModelForm callers and direct ``.save()`` paths.

        Races between two concurrent creates are unavoidable here —
        the spec treats the CAS path as service-layer. For generated
        codes this is not reachable in practice because league abbrev
        is unique per tournament and stage order is unique per league,
        so the code string is deterministic. For host-supplied /
        imported codes the narrow window (two concurrent inserts
        across two stages inside the same tournament with the same
        override code) is the documented v1 limitation."""
        if not self._has_stage():
            return
        code = self.code or self._generate_code()
        if not code:
            return
        qs = type(self)._base_manager.filter(
            stage__league__tournament_id=self._tournament().pk,
            code=code,
        )
        if self.pk is not None:
            qs = qs.exclude(pk=self.pk)
        if qs.exists():
            self._add_error(
                errors,
                "code",
                f"Match code {code!r} already exists in this tournament.",
            )


# ---------------------------------------------------------------------------
# Referee family — spec §5.2
# ---------------------------------------------------------------------------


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


class ScheduleTemplate(models.Model):
    """Per-tournament scheduling defaults, auto-created with Tournament.

    ``tournament.schedule_template`` is expected to always exist —
    materialised by ``_ensure_schedule_template`` on Tournament creation
    and by the data-migration back-fill for pre-existing tournaments.
    The ``DEFAULT_*`` class attributes are the single source of truth
    shared with future resolvers (#41 league overrides, #26
    auto-placement) and the :func:`soccer.scheduling.effective_match_duration`
    resolver consumed by :meth:`MatchReferee.clean` (spec §5.2).
    """

    DEFAULT_MATCH_DURATION = datetime.timedelta(minutes=25)
    DEFAULT_BREAK = datetime.timedelta(minutes=5)
    # ``break_between_matches`` is allowed to be zero (back-to-back
    # slots), so its minimum differs from ``default_match_duration``.
    MIN_MATCH_DURATION = datetime.timedelta(seconds=1)
    MIN_BREAK = datetime.timedelta(0)

    tournament = models.OneToOneField(
        Tournament,
        on_delete=models.CASCADE,
        related_name="schedule_template",
    )
    default_match_duration = models.DurationField(
        default=DEFAULT_MATCH_DURATION,
        validators=[MinValueValidator(MIN_MATCH_DURATION)],
    )
    break_between_matches = models.DurationField(
        default=DEFAULT_BREAK,
        validators=[MinValueValidator(MIN_BREAK)],
    )
    autoplace_enabled = models.BooleanField(
        default=True,
        help_text=(
            "When off, auto-placement (#26) does not run for this "
            "tournament — hosts assign slots and referees manually."
        ),
    )

    class Meta:
        verbose_name = "schedule template"
        verbose_name_plural = "schedule templates"
        # DB-level defence so direct ORM writes (``save()``,
        # ``QuerySet.update``, ``bulk_create``) cannot bypass the
        # MinValueValidator and persist nonsense durations that the
        # scheduling generator (#26) would then trip over.
        constraints = [
            models.CheckConstraint(
                condition=models.Q(default_match_duration__gt=datetime.timedelta(0)),
                name="soccer_scheduletemplate_match_duration_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(break_between_matches__gte=datetime.timedelta(0)),
                name="soccer_scheduletemplate_break_non_negative",
            ),
        ]

    def __str__(self) -> str:
        return f"ScheduleTemplate({self.tournament})"


@receiver(
    post_save,
    sender=Tournament,
    dispatch_uid="soccer.create_schedule_template",
)
def _ensure_schedule_template(sender, instance, created, raw=False, **kwargs):
    """Auto-create a ``ScheduleTemplate`` for a new Tournament.

    Skip on ``raw=True`` so ``loaddata`` fixtures can carry their own
    template row without the defaults insert clobbering values or
    tripping the OneToOne unique constraint. ``get_or_create`` keeps
    the signal idempotent against the data-migration back-fill.
    """
    if raw or not created:
        return
    ScheduleTemplate.objects.get_or_create(tournament=instance)


class LeagueInspectionProfile(models.Model):
    """Per-league inspection config.

    The category is derived from ``core.League.league_type``:
    Soccer keeps its rules-specific Vision/Infrared split, Rescue uses
    one shared profile for Line and Maze, and OnStage gets one generic
    profile. League types without a category are not inspectable.
    """

    class Category(models.TextChoices):
        VISION = "vision", "Soccer Vision"
        INFRARED = "infrared", "Soccer Infrared"
        RESCUE = "rescue", "Rescue"
        ONSTAGE = "onstage", "OnStage"

    CATEGORY_CHOICES_BY_LEAGUE_TYPE = {
        League.Type.SOCCER: (Category.VISION, Category.INFRARED),
        League.Type.RESCUE: (Category.RESCUE,),
        League.Type.ONSTAGE: (Category.ONSTAGE,),
    }
    ROBOTS_PER_TEAM_BY_LEAGUE_TYPE = {
        League.Type.RESCUE: 1,
        League.Type.ONSTAGE: 1,
    }


    league = models.OneToOneField(
        League,
        on_delete=models.CASCADE,
        related_name="inspection_profile",
    )
    #: Hard domain cap: robot rows are auto-created from editor-facing GETs.
    #: Soccer may field multiple robots; Rescue and OnStage forms pin this
    #: value to one robot per team.
    MAX_ROBOTS_PER_TEAM = 10

    category = models.CharField(max_length=16, choices=Category.choices)
    robots_per_team = models.PositiveSmallIntegerField(
        default=2,
        validators=[MinValueValidator(1), MaxValueValidator(MAX_ROBOTS_PER_TEAM)],
        help_text="Robots auto-created per team. Lowering never deletes.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(category__in=["vision", "infrared", "rescue", "onstage"]),
                name="soccer_inspectionprofile_category_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(robots_per_team__gte=1, robots_per_team__lte=10),
                name="soccer_inspectionprofile_robots_per_team_range",
            ),
        ]

    def __str__(self):
        return f"Inspection profile for {self.league.name}"

    @classmethod
    def category_choices_for_league_type(cls, league_type):
        """Return form choices valid for a league type."""
        categories = cls.CATEGORY_CHOICES_BY_LEAGUE_TYPE.get(league_type, ())
        return [(category.value, category.label) for category in categories]

    @classmethod
    def default_category_for_league_type(cls, league_type):
        """Return the only category for single-choice league types."""
        categories = cls.CATEGORY_CHOICES_BY_LEAGUE_TYPE.get(league_type, ())
        if len(categories) == 1:
            return categories[0].value
        return None

    @classmethod
    def default_robots_per_team_for_league_type(cls, league_type):
        """Return fixed robot count for single-robot league types."""
        return cls.ROBOTS_PER_TEAM_BY_LEAGUE_TYPE.get(league_type)


class Robot(models.Model):
    """A single robot fielded by a team. Auto-created from the league
    profile's ``robots_per_team`` (see soccer.inspection.ensure_robots)."""

    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="robots")
    number = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1)],
        help_text="1-based index within the team.",
    )
    name = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["team", "number"]
        constraints = [
            models.UniqueConstraint(
                fields=["team", "number"],
                name="soccer_robot_team_number_uniq",
            ),
            # PositiveSmallIntegerField only enforces >= 0; the whole
            # feature (URL bounds, fielded-robot queries) assumes 1-based
            # numbers, and admin is a supported write path.
            models.CheckConstraint(
                condition=models.Q(number__gte=1),
                name="soccer_robot_number_gte_1",
            ),
        ]

    def __str__(self):
        return f"{self.team.name} — robot {self.number}"


class Module(models.Model):
    """A hardware module (e.g. communication module) identified by MAC.

    Tournament-scoped: the same physical MAC may recur across tournaments.
    Assigned to at most one robot; a robot may hold several modules.
    """

    tournament = models.ForeignKey(
        Tournament,
        on_delete=models.CASCADE,
        related_name="inspection_modules",
    )
    mac_address = models.CharField(
        max_length=17,
        validators=[
            RegexValidator(
                MAC_PATTERN,
                "Enter a valid MAC address (e.g. A1:B2:C3:D4:E5:F6).",
            )
        ],
    )
    label = models.CharField(max_length=100, blank=True)
    module_type = models.CharField(max_length=32, default="comm")
    robot = models.ForeignKey(
        Robot,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="modules",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["tournament", "mac_address"]
        constraints = [
            models.UniqueConstraint(
                "tournament",
                Upper("mac_address"),
                name="soccer_module_tournament_mac_ci_uniq",
            ),
        ]

    def __str__(self):
        return f"{self.mac_address} ({self.module_type})"

    def save(self, *args, **kwargs):
        if self.mac_address:
            self.mac_address = normalize_mac(self.mac_address)
        # Django's save() skips validation; run the MAC field validators
        # and the cross-tournament invariant explicitly so neither can
        # persist via the programmatic path (fail loudly), not only
        # through forms/full_clean().
        self._meta.get_field("mac_address").run_validators(self.mac_address)
        self.clean()
        super().save(*args, **kwargs)

    def clean(self):
        # The registry view scopes the robot queryset to the tournament,
        # but admin and programmatic writes bypass that: a module listed
        # under tournament A must never point at tournament B's robot.
        if (
            self.robot is not None
            and self.tournament_id is not None
            and self.robot.team.league.tournament_id != self.tournament_id
        ):
            raise ValidationError(
                {"robot": "Robot belongs to a different tournament than this module."}
            )


class Inspection(models.Model):
    """One daily inspection record per robot (latest edit wins)."""

    class Result(models.TextChoices):
        PASS = "pass", "Pass"
        FAIL = "fail", "Fail"
        CONDITIONAL = "conditional", "Conditional"

    #: Results that count as "cleared" for the soft match-flag warning.
    OK_RESULTS = frozenset({Result.PASS, Result.CONDITIONAL})

    robot = models.ForeignKey(Robot, on_delete=models.CASCADE, related_name="inspections")
    inspection_date = models.DateField()
    result = models.CharField(max_length=12, choices=Result.choices)
    inspected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-inspection_date", "robot"]
        constraints = [
            models.UniqueConstraint(
                fields=["robot", "inspection_date"],
                name="soccer_inspection_robot_date_uniq",
            ),
            models.CheckConstraint(
                condition=models.Q(result__in=["pass", "fail", "conditional"]),
                name="soccer_inspection_result_valid",
            ),
        ]

    def __str__(self):
        return f"{self.robot} on {self.inspection_date}: {self.result}"


class InspectionMeasurement(models.Model):
    """One recorded value per inspection criterion (see inspection_criteria)."""

    inspection = models.ForeignKey(
        Inspection, on_delete=models.CASCADE, related_name="measurements"
    )
    criterion_key = models.CharField(max_length=40)
    value_number = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    value_bool = models.BooleanField(null=True, blank=True)
    passed = models.BooleanField(null=True, blank=True)

    class Meta:
        ordering = ["inspection", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["inspection", "criterion_key"],
                name="soccer_measurement_inspection_key_uniq",
            ),
        ]

    def __str__(self):
        return f"{self.criterion_key} = {self.value_number or self.value_bool}"


def robot_photo_path(instance, filename):
    """media/robots/<tournament_id>/<team_id>/<filename>."""
    team = instance.robot.team
    return f"robots/{team.league.tournament_id}/{team.pk}/{filename}"


class RobotPhoto(models.Model):
    """A photo in a robot's gallery, optionally tagged to a day's inspection."""

    robot = models.ForeignKey(Robot, on_delete=models.CASCADE, related_name="photos")
    image = models.ImageField(upload_to=robot_photo_path)
    caption = models.CharField(max_length=200, blank=True)
    inspection = models.ForeignKey(
        Inspection,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="photos",
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["robot", "-created_at"]

    def __str__(self):
        return f"Photo of {self.robot}"

    def save(self, *args, **kwargs):
        # Django's save() skips validation; run the cross-robot invariant
        # explicitly so it cannot persist via the programmatic path (fail
        # loudly), not only through forms/full_clean(). Mirrors
        # Module.save().
        self.clean()
        super().save(*args, **kwargs)

    def clean(self):
        # The feature views always derive inspection from the photo's own
        # robot, but admin and programmatic writes bypass that: a photo
        # tagged to another robot's inspection renders on that robot's
        # read-only history page while the authorized image URL (scoped
        # to the photo's robot) 404s.
        if self.inspection is not None and self.inspection.robot_id != self.robot_id:
            raise ValidationError(
                {"inspection": "Inspection must belong to the same robot as the photo."}
            )


@receiver(post_delete, sender=RobotPhoto)
def _delete_robot_photo_file(sender, instance, **kwargs):
    """Remove the storage object when a RobotPhoto row is deleted.

    Django never deletes FieldFile storage objects on model deletion, and
    photos are deleted through more paths than the UI view: Django admin
    (the documented recovery path for surplus robots) and FK cascades from
    Robot/Team/Tournament all drop rows. One receiver covers every path so
    MEDIA_ROOT does not accumulate orphans.

    The storage delete is deferred to transaction.on_commit: post_delete
    fires inside any enclosing atomic block, and deleting the file
    immediately would leave a restored row pointing at a missing file if
    that transaction rolls back. Row-first ordering still holds — the
    callback runs only after the row deletion is durable. Storage errors
    in the callback are logged, not raised: an orphaned file is the
    benign failure mode, and raising from on_commit would mask the
    already-committed delete (and any later post_delete work, e.g. audit
    logging) with a spurious error.
    """
    if not instance.image:
        return
    storage, name = instance.image.storage, instance.image.name

    def _delete_file():
        try:
            storage.delete(name)
        except Exception:
            logger.warning("Failed to delete robot photo file %r from storage", name, exc_info=True)

    transaction.on_commit(_delete_file)


class MatchCapabilityToken(models.Model):
    """Per-match, single-use bearer credential for the referee app.

    The link carries ``<selector>.<secret>``. ``selector`` is the public,
    indexed lookup key; ``verifier_hash`` is the SHA-256 of the high-entropy
    secret, compared in constant time. The token IS the match selector, so a
    write can only ever land on ``match``.
    """

    SELECTOR_BYTES = 16
    SECRET_BYTES = 32

    selector = models.CharField(max_length=64, unique=True)
    verifier_hash = models.CharField(max_length=64)
    match = models.ForeignKey(
        "soccer.Match", on_delete=models.CASCADE, related_name="capability_tokens"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="minted_capability_tokens",
    )
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"token for {self.match_id} (sel={self.selector[:6]}…)"

    @staticmethod
    def hash_secret(secret: str) -> str:
        return hashlib.sha256(secret.encode("utf-8")).hexdigest()

    @classmethod
    def mint(cls, *, match, created_by, ttl):
        selector = secrets.token_urlsafe(cls.SELECTOR_BYTES)
        secret = secrets.token_urlsafe(cls.SECRET_BYTES)
        token = cls.objects.create(
            selector=selector,
            verifier_hash=cls.hash_secret(secret),
            match=match,
            created_by=created_by,
            expires_at=timezone.now() + ttl,
        )
        return token, f"{selector}.{secret}"

    def verify_secret(self, secret: str) -> bool:
        return secrets.compare_digest(self.verifier_hash, self.hash_secret(secret))

    def is_live(self, now=None) -> bool:
        now = timezone.now() if now is None else now
        return self.revoked_at is None and self.expires_at > now


class ResultSubmission(models.Model):
    """Idempotency record: one row per accepted (token, idempotency_key)."""

    token = models.ForeignKey(
        MatchCapabilityToken, on_delete=models.CASCADE, related_name="submissions"
    )
    idempotency_key = models.CharField(max_length=128)
    request_hash = models.CharField(max_length=64)
    response_status = models.PositiveSmallIntegerField()
    response_body = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["token", "idempotency_key"],
                name="soccer_resultsubmission_token_key_uniq",
            )
        ]

    def __str__(self):
        return f"submission {self.idempotency_key!r} for token {self.token_id}"


# Audit-log registration — placed at module bottom so the import happens
# after the model class is fully defined. Matches the pattern in
# core.models (spec §5.2 + issue #38 scope).
from auditlog.registry import auditlog  # noqa: E402

auditlog.register(Match)
# ScheduleTemplate holds per-tournament scheduling defaults that directly
# drive the generated match grid. Host edits must be traceable for the
# "why did schedules change?" forensic path.
auditlog.register(ScheduleTemplate)

# Inspection feature — config and per-robot records must be traceable for
# the "who certified this robot / changed this MAC?" forensic path.
auditlog.register(LeagueInspectionProfile)
auditlog.register(Robot)
auditlog.register(Module)
auditlog.register(Inspection)
auditlog.register(InspectionMeasurement)
auditlog.register(RobotPhoto)
