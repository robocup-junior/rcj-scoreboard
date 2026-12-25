"""The Match row: fixture, result, state machine and invariants."""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from core.models import Field, League, Stage, Team, Tournament
from core.visibility import Visibility
from soccer.models.config import SOCCER_LEAGUE_APP, STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS


def match_code(abbrev: str, order: int, sequence: int, is_bye: bool = False) -> str:
    """The code a stage match gets by default: ``IR#2:07`` (``:BYE`` for a bye)."""
    base = f"{abbrev}#{order}:{sequence:02d}"
    return f"{base}:BYE" if is_bye else base


class MatchQuerySet(models.QuerySet):
    def published(self):
        """Matches teams, notifications, calendar feeds and the public schedule may show."""
        return self.filter(visibility=Visibility.PUBLISHED)

    def internal(self):
        return self.filter(visibility=Visibility.INTERNAL)

    def holding_a_slot(self):
        """Without the cancelled and withdrawn matches: those keep no table, team or person busy."""
        return self.exclude(status__in=Match.SLOTLESS_STATUSES)

    def with_timing(self):
        """Joins the rows ``effective_match_duration`` and the rest rule read, so they cost no query."""
        return self.select_related(
            "stage__league__tournament__schedule_template", "stage__league__schedule_overrides"
        )


class Match(models.Model):
    """A fixture that carries its own result; byes are ``is_bye=True`` rows.

    ``save()`` normalises, validates and bumps ``version``; bulk paths bypass this on purpose.
    """

    class Status(models.TextChoices):
        SCHEDULED = "scheduled", "Scheduled"
        COMPLETED = "completed", "Completed"
        FORFEITED = "forfeited", "Forfeited"
        CANCELLED = "cancelled", "Cancelled"
        WITHDRAWN_FORFEIT = "withdrawn_forfeit", "Withdrawn forfeit"

    REPORTED_STATUSES = frozenset({Status.COMPLETED, Status.FORFEITED, Status.WITHDRAWN_FORFEIT})
    TERMINAL_STATUSES = REPORTED_STATUSES | {Status.CANCELLED}
    REOPENABLE_STATUSES = frozenset({Status.COMPLETED, Status.FORFEITED})
    #: A match in one of these holds no table, team or person.
    SLOTLESS_STATUSES = frozenset({Status.CANCELLED, Status.WITHDRAWN_FORFEIT})

    stage = models.ForeignKey(Stage, on_delete=models.CASCADE, related_name="matches")
    # The stage's tournament, copied on save (bulk writers set it themselves), so the database
    # can hold numbers and codes unique per tournament. Not indexed on its own: the two
    # unique constraints below start with it.
    tournament = models.ForeignKey(
        Tournament,
        on_delete=models.CASCADE,
        related_name="+",
        editable=False,
        db_index=False,
    )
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
    number = models.PositiveIntegerField(
        null=True,
        blank=True,
        db_index=True,
        help_text=(
            "The match number, unique in the tournament (byes have none). Given out when the "
            "fixtures are made; never renumbered (soccer.match_numbers)."
        ),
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
    field = models.ForeignKey(
        Field,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="matches",
    )

    comment = models.TextField(blank=True, default="")
    # Which teams the comment is about: the committee's review starts their note from it.
    comment_about_home = models.BooleanField(default=False)
    comment_about_away = models.BooleanField(default=False)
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
    # The submitting device's own clock when the result was sent (optional, advisory; the
    # server time above is the record). Lets staff spot a double press or two scorers.
    device_submitted_at = models.DateTimeField(null=True, blank=True)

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

    importance_override = models.FloatField(
        null=True,
        blank=True,
        validators=[MinValueValidator(0.0), MaxValueValidator(1.0)],
        help_text=(
            "How important the match is, 0 to 1, set by hand. Blank works it out from the "
            "stage and the standings; 0.5 or more counts as important (soccer.importance)."
        ),
    )

    # Publication is per match. Publishing a round or stage is a bulk action
    # (``soccer.publish.matches``). ``published_at`` doubles as the change marker: it is set on
    # publish and on republish and cleared on unpublish. Neither bumps ``version``.
    visibility = models.CharField(
        max_length=10, choices=Visibility.choices, default=Visibility.INTERNAL
    )
    published_at = models.DateTimeField(null=True, blank=True)
    hide_placeholders = models.BooleanField(
        default=False,
        help_text=(
            "Show an empty slot as 'Opponent to be decided' instead of its placeholder "
            "('Winner SF1'). Only matters while a side has no team."
        ),
    )
    # Set when a match was added to a round whose other matches are all published: the host
    # is asked "Publish this one too?" (see ``soccer.publish.matches``) until they answer.
    publish_prompt_pending = models.BooleanField(default=False)
    # What teams and the public see (``soccer.publish.snapshot``): written on publish, cleared on
    # unpublish. Staff can change the working values without touching it.
    published_snapshot = models.JSONField(null=True, blank=True)

    version = models.PositiveIntegerField(default=0)
    external_ref = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = MatchQuerySet.as_manager()

    class Meta:
        ordering = ["stage", "sequence", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(visibility__in=["internal", "published"]),
                name="soccer_match_visibility_valid",
            ),
            models.UniqueConstraint(
                fields=["stage", "sequence"],
                name="soccer_match_stage_sequence_uniq",
            ),
            models.UniqueConstraint(
                fields=["tournament", "code"],
                name="soccer_match_tournament_code_uniq",
            ),
            models.UniqueConstraint(
                fields=["tournament", "number"],
                name="soccer_match_tournament_number_uniq",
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
                fields=["field", "scheduled_start"],
                name="soccer_match_field_start_idx",
            ),
        ]

    # Same-status saves are always allowed so comment/schedule edits pass.
    _ALLOWED_NEXT_STATUS = {
        Status.SCHEDULED: frozenset(Status.values),
        **{status: frozenset({status}) for status in TERMINAL_STATUSES},
    }

    _RESULT_FIELDS = ("home_goals", "away_goals", "home_points", "away_points")
    # Columns save() may auto-fill; joined onto any caller-supplied update_fields.
    _AUTOFILL_FIELDS = frozenset(
        {"code", "number", "tournament", "status", "version", "updated_at", *_RESULT_FIELDS}
    )

    def __str__(self):
        return self.code or f"Match #{self.pk or '?'}"

    def save(self, *args, **kwargs):
        if getattr(self, "_published_view", False):
            raise RuntimeError("A published view of a match is read-only; save the real row.")
        self.clean()
        if self.pk is None:
            self.fix_duration()
        if self.pk is not None:
            self.version = (self.version or 0) + 1
            if kwargs.get("update_fields") is not None:
                kwargs["update_fields"] = list(set(kwargs["update_fields"]) | self._AUTOFILL_FIELDS)
        super().save(*args, **kwargs)

    def fix_duration(self):
        """Give a new match its duration from the default of this moment.

        Later changes to the league or template default never touch existing matches.
        Every creation path goes through ``save()`` except ``bulk_create``, which calls this.
        """
        if self.duration is None:
            from soccer.schedule.timing import league_slot

            self.duration = league_slot(self.stage.league)

    def clean(self):
        """Normalise then validate; shared by save() and ModelForm callers. A match without a
        stage is left alone: the form reports the missing field, the database refuses the row."""
        super().clean()
        if self.stage_id is None:
            return
        self.tournament_id = self.stage.league.tournament_id
        # Before the auto-fills: scoring a league that is not soccer raises, and the stage
        # is the error to show.
        if (
            self.stage.league_app != SOCCER_LEAGUE_APP
            or self.stage.league.league_type != League.Type.SOCCER
        ):
            raise ValidationError({"stage": ["Matches can only be added to soccer stages."]})
        stored = self._stored_values()
        self._apply_auto_fills()
        self._normalize_code()
        self._normalize_number(stored)
        if errors := self._validation_errors(stored):
            raise ValidationError(errors)

    def _stored_values(self) -> dict | None:
        """The values of the saved row that the checks compare with, ``None`` for a new match."""
        if self.pk is None:
            return None
        return (
            type(self)
            ._base_manager.filter(pk=self.pk)
            .values("status", "tournament_id", "code", "number")
            .first()
        )

    #: Snapshot key -> words, for the "what changed" text.
    SNAPSHOT_LABELS = {
        "start": "start time",
        "duration": "duration",
        "field": "field",
        "home_team": "home team",
        "away_team": "away team",
        "home_placeholder": "home placeholder",
        "away_placeholder": "away placeholder",
        "hide_placeholders": "placeholder display",
        "referees": "referees",
        "cancelled": "cancelled",
        "effective_duration": "duration",
    }

    NOT_SCHEDULED_LABEL = "Not scheduled"
    PAIRING_PENDING_LABEL = "Pairing pending"

    @property
    def is_published(self) -> bool:
        return self.visibility == Visibility.PUBLISHED

    @property
    def publish_state(self) -> str:
        """``internal``, ``published`` or ``changed`` (published, with unpublished changes)."""
        from core.publish.state import state

        return state(self) if self.is_published else Visibility.INTERNAL.value

    @property
    def publish_state_label(self) -> str:
        from core.publish.state import label

        return label(self.publish_state)

    @property
    def unpublished_changes(self) -> list[str]:
        """Names of the working values that differ from what is published."""
        from core.publish.state import differences

        return differences(self)

    def publish_snapshot(self) -> dict:
        """What teams and the public would see if the match were published now."""
        from soccer.publish.snapshot import SNAPSHOT_COLUMNS, snapshot_from
        from soccer.schedule.timing import effective_match_duration

        return snapshot_from(
            {
                **{name: getattr(self, name) for name in SNAPSHOT_COLUMNS},
                "effective_duration": effective_match_duration(self),
                "referees": sorted([r.referee_id, r.role] for r in self.match_referees.all())
                if self.pk
                else [],
            }
        )

    def side_label_for_teams(self, side: str) -> str:
        """The side as teams and the public see it: the team, else the placeholder text, or
        "Opponent to be decided" when this match hides its placeholders."""
        team = getattr(self, f"{side}_team")
        if team is not None:
            return team.name
        return (
            "Opponent to be decided" if self.hide_placeholders else getattr(self, f"{side}_label")
        )

    @property
    def public_home_label(self) -> str:
        return self.side_label_for_teams("home")

    @property
    def public_away_label(self) -> str:
        return self.side_label_for_teams("away")

    @property
    def is_unscheduled(self) -> bool:
        """Generated but not placed yet: ``scheduled`` status without a kickoff."""
        return self.status == self.Status.SCHEDULED and self.scheduled_start is None

    @property
    def is_pairing_pending(self) -> bool:
        """Planned ahead, teams not known yet: a later Swiss round or a knockout slot."""
        return (
            self.status == self.Status.SCHEDULED
            and not self.is_bye
            and (self.home_team_id is None or self.away_team_id is None)
        )

    @property
    def status_label(self) -> str:
        """The status as shown to people: "Not scheduled" until the match has a time, and
        "Pairing pending" while it has a time but not its teams."""
        if self.is_unscheduled:
            return self.NOT_SCHEDULED_LABEL
        if self.is_pairing_pending:
            return self.PAIRING_PENDING_LABEL
        return self.get_status_display()

    @property
    def capped_goals(self):
        """Counted ``(home, away)`` when the league's goal-difference cap cut the game down."""
        from soccer.results.scoring import capped_goals

        return capped_goals(self, self.stage.league.goal_diff_cap)

    @property
    def is_reopenable(self) -> bool:
        return self.status in self.REOPENABLE_STATUSES

    @property
    def is_assignable(self) -> bool:
        """Referees can be added to a match still to play and, for the record, to a played one:
        who officiated is part of the match's history. Cancelled, forfeited and
        withdrawn matches have no referees to change."""
        return self.status in (self.Status.SCHEDULED, self.Status.COMPLETED)

    @property
    def is_played(self) -> bool:
        """Completed: its result stays when the schedule record is corrected."""
        return self.status == self.Status.COMPLETED

    @property
    def is_reschedulable(self) -> bool:
        """The schedule (time, field, referees) can change: a match still to play or, with the
        red confirmation, a played one. Byes have no slot to move."""
        return not self.is_bye and self.is_assignable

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

    @staticmethod
    def _bye_shape(scheme):
        return {
            "home_goals": scheme.bye_home_goals,
            "away_goals": 0,
            "home_points": scheme.points_win,
            "away_points": 0,
        }

    @property
    def home_label(self) -> str:
        """The home team's name, else a readable placeholder ("Winner SF1"), else "TBD"."""
        return self._side_label("home")

    @property
    def away_label(self) -> str:
        return self._side_label("away")

    def _side_label(self, side):
        # Imported here: soccer.fixtures imports this module.
        from soccer.fixtures.labels import humanize_placeholder

        team = getattr(self, f"{side}_team")
        return team.name if team else humanize_placeholder(getattr(self, f"{side}_placeholder"))

    def _generate_code(self):
        stage = self.stage
        return match_code(stage.league.abbrev, stage.order, self.sequence, self.is_bye)

    def _apply_auto_fills(self):
        """Idempotent: bye canonical shape, or auto points for a completed row."""
        scheme = self.stage.league.scoring()
        if self.is_bye:
            self.status = self.Status.COMPLETED
            for field, value in self._bye_shape(scheme).items():
                if getattr(self, field) is None:
                    setattr(self, field, value)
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
        if not self.code:
            self.code = self._generate_code()
        elif self.is_bye and not self.code.endswith(":BYE"):
            self.code = f"{self.code}:BYE"

    def _normalize_number(self, stored):
        """A bye has no number; any other match gets the tournament's next free one. The
        tournament's counter covers a number given by hand, unless the stored row holds it."""
        if self.is_bye:
            self.number = None
        elif self.number is None:
            from soccer.match_numbers import reserve_numbers

            self.number = reserve_numbers(self.tournament_id)
        elif stored is None or (stored["tournament_id"], stored["number"]) != (
            self.tournament_id,
            self.number,
        ):
            from soccer.models.schedule import ScheduleTemplate

            ScheduleTemplate.objects.get_or_create(tournament_id=self.tournament_id)
            ScheduleTemplate.objects.filter(
                tournament_id=self.tournament_id, last_match_number__lt=self.number
            ).update(last_match_number=self.number)

    def _validation_errors(self, stored):
        """``{field: [messages]}``; lists so several problems on one field accumulate.
        ``stored``: :meth:`_stored_values`."""
        errors: dict[str, list[str]] = {}

        def err(field, message):
            errors.setdefault(field, []).append(message)

        if stored and self.status not in self.allowed_next_statuses(stored["status"]):
            err(
                "status",
                f"Transition {stored['status']}→{self.status} is not allowed. "
                "Use the reopen endpoint for completed/forfeited rows; cancelled is terminal.",
            )

        if self.is_bye:
            self._record_bye_errors(err)
        else:
            self._record_status_shape_errors(err)

        self._record_fk_errors(err, self.stage)
        self._record_stage_round_errors(err, self.stage)
        self._record_taken_errors(err, stored)
        return errors

    def _record_reporter_errors(self, err, label):
        if self.reported_by_id is None:
            err("reported_by", f"{label} requires reported_by.")
        if self.reported_at is None:
            err("reported_at", f"{label} requires reported_at.")

    def _record_status_shape_errors(self, err):
        st = self.status
        if st in (self.Status.SCHEDULED, self.Status.CANCELLED):
            if any(getattr(self, field) is not None for field in self._RESULT_FIELDS):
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
                self.stage.stage_type == STAGE_TYPE_SINGLE_ELIM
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
        pw = self.stage.league.scoring().points_win
        if (self.home_points, self.away_points) not in {(pw, 0), (0, pw)}:
            err(
                "__all__",
                f"{st} requires points {pw}:0 or 0:{pw}; got "
                f"{self.home_points}:{self.away_points}.",
            )
        self._record_reporter_errors(err, st)

    def _record_bye_errors(self, err):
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
        for field, want in self._bye_shape(self.stage.league.scoring()).items():
            if getattr(self, field) != want:
                err(field, f"Byes must have {field}={want}.")

    def _record_fk_errors(self, err, stage):
        if self.home_team_id is not None and self.home_team_id == self.away_team_id:
            err("__all__", "home_team and away_team must be different teams.")
        for side in ("home_team", "away_team"):
            team = _fetch_related(self, side)
            if team is not None and team.league_id != stage.league_id:
                err(side, f"{side} must belong to the stage's league.")
        pitch = _fetch_related(self, "field")
        if pitch is not None and pitch.tournament_id != stage.league.tournament_id:
            err("field", "Field must belong to the stage's tournament.")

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
        else:
            round_ = _fetch_related(self, "stage_round")
            if round_ is not None and round_.stage_id != self.stage_id:
                err("stage_round", "stage_round must belong to the same stage as the match.")

    def _record_taken_errors(self, err, stored):
        """Codes and numbers are unique per tournament (a database constraint too); this names
        the field. One the stored row holds already was checked when it got it.

        Rescue runs share both: a run keeps the code it was printed with when its league is
        renamed, so a league that takes the old code next must not reuse it."""
        from rescue.models import RescueRun

        tournament_id = self.stage.league.tournament_id
        kept = stored if stored and stored["tournament_id"] == tournament_id else {}
        others = type(self)._base_manager.filter(tournament_id=tournament_id).exclude(pk=self.pk)
        if kept.get("code") != self.code:
            if others.filter(code=self.code).exists():
                err("code", f"Match code {self.code!r} already exists in this tournament.")
            elif RescueRun.first_code_held(tournament_id, [self.code]):
                err("code", f"Match code {self.code!r} is held by a Rescue run of this tournament.")
        if self.number is not None and kept.get("number") != self.number:
            runs = RescueRun.objects.filter(tournament_id=tournament_id, number=self.number)
            if others.filter(number=self.number).exists() or runs.exists():
                err("number", f"Number {self.number} already exists in this tournament.")

    @property
    def short_code(self) -> str:
        """The code without its league and stage: ``SF1`` of ``IR#1:SF1``."""
        return self.code.partition(":")[2] or self.code

    @property
    def label(self) -> str:
        """``#37`` for compact places; ``Match #<pk>`` only for a bye, which has no number."""
        return f"#{self.number}" if self.number is not None else (self.code or "bye")

    @property
    def long_label(self) -> str:
        """``#37 (go26 · SE · Swiss R3)``: number first, the global identifier in brackets."""
        if self.number is None:
            return self.code
        stage = self.stage
        return f"#{self.number} ({stage.league.tournament.slug} · {stage.league.abbrev} · {stage.name})"


def _fetch_related(instance, name):
    """The related object behind FK ``name``, or ``None`` when unset or dangling."""
    if getattr(instance, f"{name}_id") is None:
        return None
    try:
        return getattr(instance, name)
    except models.ObjectDoesNotExist:
        return None
