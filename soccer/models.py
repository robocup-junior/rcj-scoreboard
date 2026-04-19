"""Per-stage configuration for soccer leagues."""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models

from core.models import Stage, StageEntry, Team, Venue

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
                name="soccer_venueavail_venue_date_idx",
            ),
        ]

    def __str__(self):
        return f"{self.venue} {self.date} {self.starts_at}-{self.ends_at}"


# ---------------------------------------------------------------------------
# Match — spec §5.2
# ---------------------------------------------------------------------------

_MATCH_STATUSES = (
    "scheduled",
    "completed",
    "forfeited",
    "cancelled",
    "withdrawn_forfeit",
)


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
    reported_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reported_matches",
    )
    reported_at = models.DateTimeField(null=True, blank=True)

    version = models.PositiveIntegerField(default=0)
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
            models.CheckConstraint(
                condition=models.Q(status__in=list(_MATCH_STATUSES)),
                name="soccer_match_status_valid",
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
        """Enforce state machine, auto-fill bye/points, generate the
        match code, and bump ``version`` on every update.

        Acceptance criteria (#16) tie several behaviours to save():

        * state-machine + invariants run here so raw ``.save()`` can't
          bypass them — ``clean()`` reuses the same routine;
        * ``is_bye=True`` rows are coerced to ``(completed, 10:0,
          points_win:0)`` to keep a single happy path for callers;
        * ``home_points``/``away_points`` auto-compute on completion
          only when both are null — an explicit override stays;
        * ``code`` is generated (or re-suffixed with ``:BYE``) before
          the DB write so the ``(stage, code)`` uniqueness constraint
          sees a stable value;
        * ``version`` bumps by 1 on update. The compare-and-swap
          described in spec §10.5 is the service-layer path and uses
          ``filter(version=N).update()`` — it sidesteps ``save()``.
        """
        # is_bye defaults: fill in the canonical bye shape *before*
        # validation runs so callers can ``Match(is_bye=True, ...)``
        # without spelling out 10:0 / win:0.
        if self.is_bye:
            t = self._tournament()
            if self.status != self.Status.COMPLETED:
                self.status = self.Status.COMPLETED
            if self.home_goals is None:
                self.home_goals = 10
            if self.away_goals is None:
                self.away_goals = 0
            if self.home_points is None:
                self.home_points = t.points_win
            if self.away_points is None:
                self.away_points = 0

        # Points auto-compute: only when BOTH are null, so an explicit
        # override (e.g., host adjudication) survives.
        if (
            not self.is_bye
            and self.status == self.Status.COMPLETED
            and self.home_goals is not None
            and self.away_goals is not None
            and self.home_points is None
            and self.away_points is None
        ):
            self.home_points, self.away_points = self._auto_points()

        errors = {}
        self._validate(errors)
        if errors:
            raise ValidationError(errors)

        # Code is generated AFTER validation so a user-supplied code
        # could in principle bypass the auto-format; that is the intent
        # for edge cases where a host imports matches from an external
        # system. We still append ``:BYE`` if missing.
        if not self.code:
            self.code = self._generate_code()
        elif self.is_bye and not self.code.endswith(":BYE"):
            self.code = f"{self.code}:BYE"

        if self.pk is not None:
            self.version = (self.version or 0) + 1

        super().save(*args, **kwargs)

    def clean(self):
        """Run state-machine + invariant checks for ModelForm callers."""
        super().clean()
        errors = {}
        self._validate(errors)
        if errors:
            raise ValidationError(errors)

    # ------------------------------------------------------------------ helpers

    def _tournament(self):
        """Resolve the owning tournament via the FK chain."""
        return self.stage.league.tournament

    def _auto_points(self):
        """Compute (home_points, away_points) from goals + points scheme.

        Called only when both goals are set. Ties use ``points_draw``;
        wins use ``(points_win, points_loss)`` oriented to home/away.
        """
        t = self._tournament()
        if self.home_goals > self.away_goals:
            return (t.points_win, t.points_loss)
        if self.home_goals < self.away_goals:
            return (t.points_loss, t.points_win)
        return (t.points_draw, t.points_draw)

    def _generate_code(self):
        """Return ``{abbrev}#{order}:{seq:02d}`` with ``:BYE`` suffix
        for bye rows."""
        base = f"{self.stage.league.abbrev}#{self.stage.order}:{self.sequence:02d}"
        return f"{base}:BYE" if self.is_bye else base

    def _load_previous_status(self):
        """Return the persisted ``status`` for this row, or None if the
        row is brand new."""
        if self.pk is None:
            return None
        return type(self)._base_manager.filter(pk=self.pk).values_list("status", flat=True).first()

    # ------------------------------------------------------------------ validation

    def _validate(self, errors):
        """Populate ``errors`` with state-machine + invariant failures.

        Split from clean()/save() so both entry points share one
        implementation. Mutates the caller's dict rather than raising;
        the caller raises ``ValidationError(errors)`` when non-empty.
        """
        self._validate_state_machine(errors)
        self._validate_invariants(errors)
        self._validate_code_unique_per_tournament(errors)

    def _validate_state_machine(self, errors):
        """Reject the blocked transitions documented in spec §5.2.

        Create-time (``pk is None``) permits any initial status — hosts
        sometimes import completed matches from an external system,
        and the invariant checks are strong enough to keep the row
        internally consistent.
        """
        prev = self._load_previous_status()
        if prev is None or prev == self.status:
            return
        if prev == self.Status.CANCELLED:
            errors.setdefault(
                "status",
                "cancelled is terminal; create a replacement match instead.",
            )
            return
        if prev == self.Status.COMPLETED and self.status == self.Status.SCHEDULED:
            errors.setdefault(
                "status",
                "completed→scheduled is blocked; use the reopen endpoint.",
            )
            return
        if prev == self.Status.FORFEITED and self.status == self.Status.COMPLETED:
            errors.setdefault(
                "status",
                "forfeited→completed is blocked; reopen the match first.",
            )

    def _validate_invariants(self, errors):
        """Enforce the per-status field invariants from spec §5.2."""
        if self.is_bye:
            self._validate_bye_invariants(errors)
            return

        st = self.status
        if st == self.Status.SCHEDULED:
            if any(
                v is not None
                for v in (
                    self.home_goals,
                    self.away_goals,
                    self.home_points,
                    self.away_points,
                )
            ):
                errors.setdefault(
                    "status",
                    "scheduled matches must carry no goals or points.",
                )
        elif st == self.Status.COMPLETED:
            if self.home_goals is None or self.away_goals is None:
                errors.setdefault(
                    "home_goals",
                    "completed requires both home_goals and away_goals.",
                )
            if self.reported_by_id is None or self.reported_at is None:
                errors.setdefault(
                    "reported_by",
                    "completed requires reported_by and reported_at.",
                )
        elif st == self.Status.FORFEITED:
            if self.home_points is None or self.away_points is None:
                errors.setdefault(
                    "home_points",
                    "forfeited requires explicit home_points and away_points.",
                )
            if self.reported_by_id is None or self.reported_at is None:
                errors.setdefault(
                    "reported_by",
                    "forfeited requires reported_by and reported_at.",
                )
        elif st == self.Status.CANCELLED:
            if any(
                v is not None
                for v in (
                    self.home_goals,
                    self.away_goals,
                    self.home_points,
                    self.away_points,
                )
            ):
                errors.setdefault(
                    "status",
                    "cancelled matches must carry no goals or points.",
                )
        elif st == self.Status.WITHDRAWN_FORFEIT:
            if self.home_goals != 0 or self.away_goals != 0:
                errors.setdefault(
                    "home_goals",
                    "withdrawn_forfeit requires goals 0:0.",
                )
            if self.home_points is None or self.away_points is None:
                errors.setdefault(
                    "home_points",
                    "withdrawn_forfeit requires explicit points.",
                )
            if self.reported_by_id is None or self.reported_at is None:
                errors.setdefault(
                    "reported_by",
                    "withdrawn_forfeit requires reported_by and reported_at.",
                )

    def _validate_bye_invariants(self, errors):
        """Byes carry the canonical 10:0 / (points_win : 0) shape."""
        t = self._tournament()
        if self.status != self.Status.COMPLETED:
            errors.setdefault("is_bye", "is_bye=True requires status=completed.")
        if self.home_team_id is None:
            errors.setdefault("home_team", "Byes must have home_team set.")
        if self.away_team_id is not None:
            errors.setdefault("away_team", "Byes must not have away_team set.")
        if self.home_goals != 10 or self.away_goals != 0:
            errors.setdefault("home_goals", "Byes must have goals 10:0.")
        if self.home_points != t.points_win or self.away_points != 0:
            errors.setdefault(
                "home_points",
                f"Byes must have points {t.points_win}:0.",
            )

    def _validate_code_unique_per_tournament(self, errors):
        """Acceptance criterion: match codes are unique within a
        tournament. The DB constraint only covers (stage, code); a
        Python check plugs the cross-stage gap for ModelForm callers
        and direct ``.save()`` paths."""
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
            errors.setdefault(
                "code",
                f"Match code {code!r} already exists in this tournament.",
            )


# Audit-log registration — placed at module bottom so the import happens
# after the model class is fully defined. Matches the pattern in
# core.models (spec §5.2 + issue #38 scope).
from auditlog.registry import auditlog  # noqa: E402

auditlog.register(Match)
