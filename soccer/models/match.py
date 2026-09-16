"""The Match row: fixture, result, state machine and invariants."""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from core.models import Stage, Team, Venue
from soccer.models.config import STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS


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
