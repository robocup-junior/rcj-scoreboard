"""The Match row: fixture, result, state machine and invariants."""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from core.models import Stage, Team, Venue
from soccer.models.config import STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS


class Match(models.Model):
    """A fixture that carries its own result; byes are ``is_bye=True`` rows.

    ``save()`` normalises the row (bye shape, auto points, code), validates the
    state machine and per-status invariants, and bumps ``version`` on update.
    Bulk paths (``.update()``, ``bulk_create``) bypass all of this on purpose.
    """

    class Status(models.TextChoices):
        SCHEDULED = "scheduled", "Scheduled"
        COMPLETED = "completed", "Completed"
        FORFEITED = "forfeited", "Forfeited"
        CANCELLED = "cancelled", "Cancelled"
        WITHDRAWN_FORFEIT = "withdrawn_forfeit", "Withdrawn forfeit"

    #: Statuses that carry a sporting result.
    REPORTED_STATUSES = frozenset({Status.COMPLETED, Status.FORFEITED, Status.WITHDRAWN_FORFEIT})
    #: Every status other than ``scheduled``.
    TERMINAL_STATUSES = REPORTED_STATUSES | {Status.CANCELLED}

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

    # Nullable while a bracket / Swiss slot is still a placeholder.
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
        # RESTRICT (not PROTECT): a direct StageRound delete is refused while matches
        # reference it, but a Stage/Tournament cascade sweeps both sides in one pass.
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
            models.UniqueConstraint(
                fields=["stage", "sequence"],
                name="soccer_match_stage_sequence_uniq",
            ),
            models.UniqueConstraint(
                fields=["stage", "code"],
                name="soccer_match_stage_code_uniq",
            ),
            # Inner Meta cannot see ``Status``; a test pins this list to ``Status.values``.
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

    # Same-status saves are always allowed so comment/schedule edits pass.
    _ALLOWED_NEXT_STATUS = {
        Status.SCHEDULED: frozenset(Status.values),
        Status.COMPLETED: frozenset({Status.COMPLETED}),
        Status.FORFEITED: frozenset({Status.FORFEITED}),
        Status.WITHDRAWN_FORFEIT: frozenset({Status.WITHDRAWN_FORFEIT}),
        Status.CANCELLED: frozenset({Status.CANCELLED}),
    }

    # Columns save() may auto-fill; joined onto any caller-supplied update_fields.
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

    def __str__(self):
        return self.code or f"Match #{self.pk or '?'}"

    def save(self, *args, **kwargs):
        self.clean()
        if self.pk is not None:
            self.version = (self.version or 0) + 1
            if kwargs.get("update_fields") is not None:
                kwargs["update_fields"] = list(set(kwargs["update_fields"]) | self._AUTOFILL_FIELDS)
        super().save(*args, **kwargs)

    def clean(self):
        """Normalise then validate; shared by save() and ModelForm callers."""
        super().clean()
        self._apply_auto_fills()
        self._normalize_code()
        errors = self._validation_errors()
        if errors:
            raise ValidationError(errors)

    @classmethod
    def allowed_next_statuses(cls, current_status):
        return cls._ALLOWED_NEXT_STATUS.get(current_status, frozenset())

    @staticmethod
    def auto_points_for(home_goals, away_goals, scheme):
        """``(home_points, away_points)`` for a scheme with ``points_win/draw/loss``."""
        if home_goals > away_goals:
            return (scheme.points_win, scheme.points_loss)
        if home_goals < away_goals:
            return (scheme.points_loss, scheme.points_win)
        return (scheme.points_draw, scheme.points_draw)

    def _generate_code(self):
        base = f"{self.stage.league.abbrev}#{self.stage.order}:{self.sequence:02d}"
        return f"{base}:BYE" if self.is_bye else base

    def _apply_auto_fills(self):
        """Idempotent: bye canonical shape, or auto points for a completed row."""
        if self.stage_id is None:
            return
        scheme = self.stage.league.scoring()
        if self.is_bye:
            self.status = self.Status.COMPLETED
            if self.home_goals is None:
                self.home_goals = scheme.bye_home_goals
            if self.away_goals is None:
                self.away_goals = 0
            if self.home_points is None:
                self.home_points = scheme.points_win
            if self.away_points is None:
                self.away_points = 0
        elif (
            self.status == self.Status.COMPLETED
            and self.home_goals is not None
            and self.away_goals is not None
            and self.home_points is None
            and self.away_points is None
        ):
            # Only when both are null, so explicit host overrides survive.
            self.home_points, self.away_points = self.auto_points_for(
                self.home_goals, self.away_goals, scheme
            )

    def _normalize_code(self):
        if self.stage_id is None:
            return
        if not self.code:
            self.code = self._generate_code()
        elif self.is_bye and not self.code.endswith(":BYE"):
            self.code = f"{self.code}:BYE"

    def _validation_errors(self):
        """``{field: [messages]}``; lists so several problems on one field accumulate."""
        errors: dict[str, list[str]] = {}

        def err(field, message):
            errors.setdefault(field, []).append(message)

        prev = (
            type(self)._base_manager.filter(pk=self.pk).values_list("status", flat=True).first()
            if self.pk is not None
            else None
        )
        if prev is not None and self.status not in self.allowed_next_statuses(prev):
            err(
                "status",
                f"Transition {prev}→{self.status} is not allowed. "
                "Use the reopen endpoint for completed/forfeited rows; cancelled is terminal.",
            )

        if self.is_bye:
            self._record_bye_errors(err)
        else:
            self._record_status_shape_errors(err)

        if self.stage_id is not None:
            try:
                stage = self.stage
            except Stage.DoesNotExist:
                stage = None
            if stage is not None:
                self._record_fk_errors(err, stage)
                self._record_stage_round_errors(err, stage)
                self._record_code_uniqueness(err, stage)
        return errors

    def _has_any_result_field(self):
        return any(
            v is not None
            for v in (self.home_goals, self.away_goals, self.home_points, self.away_points)
        )

    def _record_reporter_errors(self, err, label):
        if self.reported_by_id is None:
            err("reported_by", f"{label} requires reported_by.")
        if self.reported_at is None:
            err("reported_at", f"{label} requires reported_at.")

    def _record_status_shape_errors(self, err):
        st = self.status
        if st in (self.Status.SCHEDULED, self.Status.CANCELLED):
            if self._has_any_result_field():
                err("__all__", f"{st} matches must carry no goals or points.")
            return

        if st == self.Status.COMPLETED:
            if self.home_goals is None:
                err("home_goals", "completed requires home_goals.")
            if self.away_goals is None:
                err("away_goals", "completed requires away_goals.")
            if (self.home_points is None) != (self.away_points is None):
                err(
                    "__all__",
                    "home_points and away_points must be set together "
                    "(or both null for auto-compute).",
                )
            self._record_reporter_errors(err, "completed")
            if (
                self.stage_id is not None
                and self.stage.stage_type == STAGE_TYPE_SINGLE_ELIM
                and self.home_goals is not None
                and self.home_goals == self.away_goals
            ):
                err(
                    "__all__",
                    "Single-elim matches must have a winner; a tied score "
                    "is not allowed. Record the tiebreak goals or use a "
                    "forfeit/withdrawn_forfeit status.",
                )
            return

        # forfeited / withdrawn_forfeit share the (points_win:0)/(0:points_win) shape.
        if st == self.Status.WITHDRAWN_FORFEIT:
            if self.home_goals != 0:
                err("home_goals", "withdrawn_forfeit requires home_goals=0.")
            if self.away_goals != 0:
                err("away_goals", "withdrawn_forfeit requires away_goals=0.")
        if self.stage_id is None:
            return
        pw = self.stage.league.scoring().points_win
        if (self.home_points, self.away_points) not in {(pw, 0), (0, pw)}:
            err(
                "__all__",
                f"{st} requires points {pw}:0 or 0:{pw}; got "
                f"{self.home_points}:{self.away_points}.",
            )
        self._record_reporter_errors(err, st)

    def _record_bye_errors(self, err):
        if self.stage_id is None:
            return
        scheme = self.stage.league.scoring()
        if self.status != self.Status.COMPLETED:
            err("is_bye", "is_bye=True requires status=completed.")
        if self.pk is not None and self.match_referees.exists():
            err(
                "is_bye",
                "Cannot flip is_bye=True while referee assignments "
                "exist; remove the MatchReferee rows first.",
            )
        if self.home_team_id is None:
            err("home_team", "Byes must have home_team set.")
        if self.away_team_id is not None:
            err("away_team", "Byes must not have away_team set.")
        if self.home_placeholder:
            err("home_placeholder", "Byes must have empty home_placeholder.")
        if self.away_placeholder:
            err("away_placeholder", "Byes must have empty away_placeholder.")
        if self.home_goals != scheme.bye_home_goals:
            err("home_goals", f"Byes must have home_goals={scheme.bye_home_goals}.")
        if self.away_goals != 0:
            err("away_goals", "Byes must have away_goals=0.")
        if self.home_points != scheme.points_win:
            err("home_points", f"Byes must have home_points={scheme.points_win}.")
        if self.away_points != 0:
            err("away_points", "Byes must have away_points=0.")

    def _record_fk_errors(self, err, stage):
        if self.home_team_id is not None and self.home_team_id == self.away_team_id:
            err("__all__", "home_team and away_team must be different teams.")
        for side in ("home_team", "away_team"):
            if getattr(self, f"{side}_id") is None:
                continue
            try:
                team = getattr(self, side)
            except Team.DoesNotExist:
                continue
            if team.league_id != stage.league_id:
                err(side, f"{side} must belong to the stage's league.")
        if self.venue_id is not None:
            try:
                venue = self.venue
            except Venue.DoesNotExist:
                venue = None
            if venue is not None and venue.tournament_id != stage.league.tournament_id:
                err("venue", "venue must belong to the stage's tournament.")

    def _record_stage_round_errors(self, err, stage):
        is_swiss = stage.stage_type == STAGE_TYPE_SWISS
        if is_swiss and self.stage_round_id is None:
            err("stage_round", "Swiss matches must reference a stage_round.")
        elif not is_swiss and self.stage_round_id is not None:
            err(
                "stage_round",
                f"stage_round must be null for stage_type={stage.stage_type!r}; "
                "only Swiss populates it.",
            )
        elif self.stage_round_id is not None:
            try:
                round_ = self.stage_round
            except models.ObjectDoesNotExist:
                return
            if round_.stage_id != self.stage_id:
                err("stage_round", "stage_round must belong to the same stage as the match.")

    def _record_code_uniqueness(self, err, stage):
        """Codes are unique per tournament; the DB only guarantees (stage, code)."""
        code = self.code or self._generate_code()
        qs = type(self)._base_manager.filter(
            stage__league__tournament_id=stage.league.tournament_id, code=code
        )
        if self.pk is not None:
            qs = qs.exclude(pk=self.pk)
        if qs.exists():
            err("code", f"Match code {code!r} already exists in this tournament.")
