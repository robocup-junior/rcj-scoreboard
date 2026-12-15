"""Rescue app models migrated from CMS slices.

Scope decisions (see the CMS migration plan, Phase 3a, Decisions D2/D3):

- ``RescueRound`` is **stage-scoped**: each Rescue stage plans its own rounds
  (Main competition: 3 of 12 min; Technical Challenge: 1 of 20 min), so the
  same "R1" can exist in several stages with its own run length.
- The rescue fields (``core.Field`` rows with ``group="rescue"``) stay
  **tournament-scoped**, shared across every league and stage in a tournament
  (the source CMS ``Field`` carries only a ``competition`` FK and a ``name``).
- ``RescueMap`` stays **stage-scoped**. Maps are genuinely per-league in the
  source (``lineMap.league``), and a Rescue league's "Main competition"
  stage is the natural owner of its maps in the target model.
"""

import datetime

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.db.models.functions import Coalesce, Greatest, NullIf

from core.activity.audit import audit_register
from rescue.constants import (
    RESCUE_STAGE_TYPE_LINE,
    RESCUE_STAGE_TYPE_MAZE,
    RESCUE_STAGE_TYPE_SIMULATION,
)


class _Seconds(models.Func):
    """A whole number of seconds as a duration (SQLite stores durations as microseconds)."""

    template = "make_interval(secs => %(expressions)s)"
    output_field = models.DurationField()

    def as_sqlite(self, compiler, connection, **extra_context):
        return self.as_sql(
            compiler, connection, template="(%(expressions)s * 1000000)", **extra_context
        )


#: Stage types that own ``RescueMap`` rows -- Simulation runs have no map
#: concept at all in the source (``models/simRun.js`` carries no ``map``
#: field, unlike ``lineRun.js``/``mazeRun.js``), so it is deliberately
#: excluded here even though it *is* a run stage (see ``RUN_STAGE_TYPES``).
MAP_STAGE_TYPES = frozenset({RESCUE_STAGE_TYPE_LINE, RESCUE_STAGE_TYPE_MAZE})

#: Stage types that own ``RescueRun``/``RescueRankingConfig`` rows. Wider
#: than ``MAP_STAGE_TYPES``: Simulation runs are scored (manually, or via
#: the judge stopwatch UI) and ranked exactly like Line/Maze, just without
#: a map to assign.
RUN_STAGE_TYPES = frozenset(
    {RESCUE_STAGE_TYPE_LINE, RESCUE_STAGE_TYPE_MAZE, RESCUE_STAGE_TYPE_SIMULATION}
)


def _validate_map_stage(stage):
    if stage.league_app != "rescue" or stage.stage_type not in MAP_STAGE_TYPES:
        raise ValidationError("Rescue maps are only available for Line/Maze stages.")


def _validate_run_stage(stage):
    if stage.league_app != "rescue" or stage.stage_type not in RUN_STAGE_TYPES:
        raise ValidationError("Rescue runs are only available for Line/Maze/Simulation stages.")


class RescueLeagueConfig(models.Model):
    """Rescue-only settings for one ``core.League`` (league_type=RESCUE),
    kept in the rescue app the same way ``inspection.LeagueInspection``
    keeps Soccer settings out of ``core``.

    ``subleague`` is the one source-CMS league (``leagues.json``) the
    league competes in. It decides the Main competition stage type at
    creation time (``rescue.league_provisioning``) and is immutable
    afterwards: changing it would leave the provisioned stages, maps and
    runs on the old discipline."""

    class Subleague(models.TextChoices):
        LINE = "line", "Rescue Line"
        LINE_ENTRY = "line_entry", "Rescue Line Entry"
        MAZE = "maze", "Rescue Maze"
        MAZE_ENTRY = "maze_entry", "Rescue Maze Entry"
        SIMULATION = "simulation", "Rescue Simulation"

    league = models.OneToOneField(
        "core.League", on_delete=models.CASCADE, related_name="rescue_config"
    )
    subleague = models.CharField(max_length=16, choices=Subleague.choices)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    subleague__in=["line", "line_entry", "maze", "maze_entry", "simulation"]
                ),
                name="rescue_leagueconfig_subleague_valid",
            ),
        ]

    def __str__(self):
        return f"{self.league}: {self.get_subleague_display()}"


#: The run length of a round, in minutes (the model, the forms and the browser checks agree).
ROUND_MINUTES = (1, 480)


class RescueRound(models.Model):
    """A named round (e.g. "R1") of one Rescue stage, with its own run length. The tournament
    is ``stage.league.tournament``."""

    stage = models.ForeignKey("core.Stage", on_delete=models.CASCADE, related_name="rescue_rounds")
    name = models.CharField(max_length=80)
    slot_minutes = models.PositiveSmallIntegerField(
        default=12,
        validators=[MinValueValidator(ROUND_MINUTES[0]), MaxValueValidator(ROUND_MINUTES[1])],
        help_text=(
            "How long a run of this round takes on the schedule, in minutes. It is set on the "
            "Runs page's Rounds card; the schedule generator and calendar items read it."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["stage", "name"]
        constraints = [
            models.UniqueConstraint(fields=["stage", "name"], name="rescue_round_stage_name_uniq"),
        ]

    def __str__(self):
        return f"{self.stage}: {self.name}"

    def clean(self):
        super().clean()
        if self.stage_id:
            _validate_run_stage(self.stage)


class RescueMap(models.Model):
    """A map/course assigned to runs within a Rescue Line or Maze stage.
    Simulation stages have no map concept (see ``MAP_STAGE_TYPES``) and
    never own ``RescueMap`` rows.

    ``definition`` holds the CMS-compatible Rescue Line editor payload:
    ``{"height": int, "width": int, "length": int, "tiles": {"<x>,<y>,<z>": ...}}``.
    Legacy ``cells`` exports are accepted by the form/import layer and normalized
    into ``tiles`` on save. The UI never needs SQL to address a single cell, so
    it stays JSON per the migration plan's JSON-vs-column rule.
    """

    stage = models.ForeignKey("core.Stage", on_delete=models.CASCADE, related_name="rescue_maps")
    name = models.CharField(max_length=120)
    width = models.PositiveSmallIntegerField(default=4, validators=[MinValueValidator(1)])
    length = models.PositiveSmallIntegerField(default=4, validators=[MinValueValidator(1)])
    height = models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(1)])
    duration_seconds = models.PositiveIntegerField(default=480, validators=[MinValueValidator(1)])
    is_finished = models.BooleanField(default=False)
    live_victims = models.PositiveSmallIntegerField(default=2, validators=[MinValueValidator(0)])
    dead_victims = models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(0)])
    definition = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["stage", "name"]
        constraints = [
            models.UniqueConstraint(fields=["stage", "name"], name="rescue_map_stage_name_uniq"),
        ]

    def __str__(self):
        return f"{self.stage}: {self.name}"

    def clean(self):
        super().clean()
        if self.stage_id:
            _validate_map_stage(self.stage)


class RescueRunCounter(models.Model):
    """Keep printed codes retired even if the whole schedule is deleted and rebuilt."""

    stage = models.OneToOneField("core.Stage", on_delete=models.CASCADE, primary_key=True)
    last_sequence = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f"{self.stage}: {self.last_sequence}"


class RescueRun(models.Model):
    """One scheduled/scored Rescue Line, Maze, or Simulation run. ``map``
    is required for Line/Maze and always null for Simulation (source:
    ``models/simRun.js`` has no ``map`` field at all -- see
    ``MAP_STAGE_TYPES``)."""

    class Status(models.TextChoices):
        PENDING = "pending", "Not started"
        RUNNING = "running", "Running"
        SCORED = "scored", "Scored"
        SIGNED = "signed", "Signed"
        #: The team did not come: a played run with score 0 and no time (``run_writes.set_no_show``).
        NO_SHOW = "no_show", "No show"

    stage = models.ForeignKey("core.Stage", on_delete=models.CASCADE, related_name="rescue_runs")
    # The stage's tournament, set with the number and code (``assign_references``), so the
    # database holds both unique per tournament, as it does for soccer matches. Not indexed on
    # its own: the two unique constraints below start with it.
    tournament = models.ForeignKey(
        "core.Tournament",
        on_delete=models.CASCADE,
        related_name="+",
        editable=False,
        db_index=False,
    )
    # The number is tournament-wide, the code follows the stage.
    number = models.PositiveIntegerField(editable=False, blank=True, db_index=True)
    code = models.CharField(max_length=40, editable=False, blank=True, db_index=True)
    round = models.ForeignKey(
        RescueRound,
        on_delete=models.PROTECT,
        related_name="runs",
        null=True,
        blank=True,
    )
    team = models.ForeignKey(
        "core.Team",
        on_delete=models.PROTECT,
        related_name="rescue_runs",
        null=True,
        blank=True,
    )
    field = models.ForeignKey("core.Field", on_delete=models.PROTECT, related_name="rescue_runs")
    map = models.ForeignKey(
        RescueMap, on_delete=models.PROTECT, related_name="runs", null=True, blank=True
    )
    start_time = models.DateTimeField(null=True, blank=True)
    normalization_group = models.CharField(max_length=80, blank=True)
    score = models.IntegerField(default=0)
    raw_score = models.IntegerField(default=0)
    time_seconds = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    adjustment = models.SmallIntegerField(
        default=0,
        validators=[MinValueValidator(-100), MaxValueValidator(100)],
        help_text="Percentage adjustment applied to the raw score.",
    )
    comment = models.TextField(blank=True)
    judge_log = models.JSONField(
        default=dict,
        blank=True,
        help_text=(
            "Raw judge-recorded scoring events (tiles/LoPs/rescueOrder/"
            "exitBonus/showedUp/misidentification) driving score/raw_score "
            "via the stage's rule set (rescue.rules). Empty when scored "
            "the plain manual way instead. Source: rcj-rescue-cms-1's "
            "persistent per-run tiles/LoPs/rescueOrder fields, consumed by "
            "helper/scoreCalculatorRules/2026.js."
        ),
    )
    rule_version = models.ForeignKey(
        "rescue.RescueRuleSetVersion",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="runs",
        help_text="The rules this run was scored with.",
    )
    # An optimistic-lock counter bumped on every save, like ``Match.version``: the calendar's
    # move of a run sends the one it was shown and is refused (409) when it changed since.
    version = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["stage", "start_time", "id"]
        indexes = [
            models.Index(fields=["stage", "status"], name="rescue_run_stage_status_idx"),
            models.Index(fields=["stage", "start_time"], name="rescue_run_stage_start_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "code"], name="rescue_run_tournament_code_uniq"
            ),
            models.UniqueConstraint(
                fields=["tournament", "number"], name="rescue_run_tournament_number_uniq"
            ),
        ]

    def __str__(self):
        team = self.team.name if self.team_id else "Unassigned"
        return f"{self.stage}: {team}"

    def save(self, *args, **kwargs):
        if self._state.adding:
            self.assign_references(self.stage, [self])
        else:
            self.version = (self.version or 0) + 1
            if kwargs.get("update_fields") is not None:
                kwargs["update_fields"] = list({*kwargs["update_fields"], "version", "updated_at"})
        super().save(*args, **kwargs)

    @property
    def reference(self):
        return f"{self.number} · {self.code}"

    @staticmethod
    @transaction.atomic
    def assign_references(stage, runs):
        """Reserve both sequences once for a single run or a batch in creation order.

        Numbers and codes are unique in the tournament, as soccer's are: the tournament lock
        taken by ``reserve_numbers`` serialises writers, and the database refuses a repeat.
        """
        from soccer.match_numbers import reserve_numbers
        from soccer.models.match import Match, match_code

        tournament_id = stage.league.tournament_id
        # reserve_numbers holds the tournament's counter lock until this transaction ends.
        first = reserve_numbers(tournament_id, len(runs))
        counter, _ = RescueRunCounter.objects.get_or_create(stage=stage)
        # The code follows the stage's order, which a reorder can change, and the league's code,
        # which the admin can change: skip a code another stage or a soccer match already
        # holds, so a code names one run or match in the tournament.
        prefix = match_code(stage.league.abbrev, stage.order, 0)[:-2]
        taken = {
            code
            for model in (RescueRun, Match)
            for code in model._base_manager.filter(
                stage__league__tournament_id=tournament_id, code__startswith=prefix
            ).values_list("code", flat=True)
        }
        for offset, run in enumerate(runs):
            code = None
            while code is None or code in taken:
                counter.last_sequence += 1
                code = match_code(stage.league.abbrev, stage.order, counter.last_sequence)
            run.tournament_id = tournament_id
            run.number = first + offset
            run.code = code
        counter.save(update_fields=["last_sequence"])

    @property
    def time_display(self):
        minutes, seconds = divmod(self.time_seconds, 60)
        return f"{minutes:02d}:{seconds:02d}"

    #: A run with no round and no map still holds its field for a while.
    MIN_LENGTH = datetime.timedelta(minutes=10)
    DEFAULT_LENGTH = datetime.timedelta(minutes=8)

    @property
    def length(self) -> datetime.timedelta:
        """How long the run holds its field, team and judge: its round's slot ("Run length" on
        the round form); with no round, its map's duration (at least ``MIN_LENGTH``). The one
        rule for the calendar card, the move checks, clashes with calendar items and the team
        schedule. Select ``round`` and ``map`` with the run. ``finish_expression`` is its SQL
        copy for queries; change both together."""
        if self.round_id is not None:
            return datetime.timedelta(minutes=self.round.slot_minutes)
        seconds = self.map.duration_seconds if self.map_id else None
        return max(
            self.MIN_LENGTH, datetime.timedelta(seconds=seconds) if seconds else self.DEFAULT_LENGTH
        )

    @classmethod
    def finish_expression(cls) -> models.ExpressionWrapper:
        """When a run row finishes, as a query expression: its start plus ``length``, so a query
        can find a run of any length by its end."""
        round_length = _Seconds(models.F("round__slot_minutes") * 60)
        map_length = Greatest(
            models.Value(cls.MIN_LENGTH),
            Coalesce(
                _Seconds(NullIf("map__duration_seconds", models.Value(0))),
                models.Value(cls.DEFAULT_LENGTH),
            ),
        )
        return models.ExpressionWrapper(
            models.F("start_time")
            + models.Case(
                models.When(round__isnull=False, then=round_length),
                default=map_length,
                output_field=models.DurationField(),
            ),
            output_field=models.DateTimeField(),
        )

    #: Statuses of a run that has not been played; such runs are not ranked.
    UNPLAYED_STATUSES = (Status.PENDING,)
    #: Statuses of a run that took place and carries a result (a no-show counts, scored 0): the
    #: ranking counts them, they lock a map, the bulk Delete keeps them, moving one asks first.
    PLAYED_STATUSES = (Status.RUNNING, Status.SCORED, Status.SIGNED, Status.NO_SHOW)
    #: Statuses of a run that is over: shown as done on the calendar, the team schedule and in
    #: reminders, and the only ones the public rounds show.
    FINISHED_STATUSES = (Status.SCORED, Status.SIGNED, Status.NO_SHOW)
    #: Statuses of a run that can still be played (gated by inspection) or is yet unscored.
    OPEN_STATUSES = (Status.PENDING, Status.RUNNING)

    @classmethod
    def status_for_result(cls, status, score, time_seconds):
        """A run that carries a result (score or time) counts as played: an
        unplayed status is advanced to SCORED so the result is ranked."""
        if status in cls.UNPLAYED_STATUSES and (score or time_seconds):
            return cls.Status.SCORED
        return status

    def clean(self):
        super().clean()
        if self.stage_id:
            _validate_run_stage(self.stage)
        tournament_id = self.stage.league.tournament_id if self.stage_id else None
        if self.team_id and self.stage_id and self.team.league_id != self.stage.league_id:
            raise ValidationError({"team": "Team must belong to the run stage's league."})
        if self.field_id and tournament_id and self.field.tournament_id != tournament_id:
            raise ValidationError({"field": "Field must belong to the same tournament as the run."})
        if self.field_id and self.field.group != "rescue":
            raise ValidationError({"field": "Choose one of the tournament's rescue fields."})
        if self.map_id and self.stage_id and self.map.stage_id != self.stage_id:
            raise ValidationError({"map": "Map must belong to the same stage as the run."})
        if self.round_id and self.stage_id and self.round.stage_id != self.stage_id:
            raise ValidationError({"round": "Round must belong to the run's stage."})
        if self.stage_id:
            if self.stage.stage_type in MAP_STAGE_TYPES and not self.map_id:
                raise ValidationError({"map": "Map is required for Line/Maze runs."})
            if self.stage.stage_type not in MAP_STAGE_TYPES and self.map_id:
                raise ValidationError({"map": "Simulation runs have no map."})


class RunPerson(models.Model):
    """A person running a run, with their role on it (core.people.service): the judge, as a
    ``soccer.MatchReferee`` is a match's referee. Picked on the run page (``rescue.run_page``)."""

    run = models.ForeignKey(RescueRun, on_delete=models.CASCADE, related_name="people")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="rescue_run_seats"
    )
    role = models.CharField(max_length=60, default="rescue.judge")

    class Meta:
        ordering = ["run", "role", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["run", "user", "role"], name="rescue_runperson_run_user_role_uniq"
            ),
        ]

    def __str__(self):
        return f"{self.user} @ {self.run} ({self.role})"


class RescueRankingConfig(models.Model):
    """Per-stage run counting, set on the Ranking page's Runs tab: how many of a team's best
    runs count (``best_n``) and whether they are added up or averaged after normalizing per
    normalization group (``count_mode``). The stage's weight in the league's Overall ranking is
    in ``documents.RankingSettings``.
    """

    class Counting(models.TextChoices):
        SUM = "sum", "Sum of the best runs"
        MEAN = "mean", "Mean of the best runs, normalized per group"

    stage = models.OneToOneField(
        "core.Stage", on_delete=models.CASCADE, related_name="rescue_ranking_config"
    )
    count_mode = models.CharField(max_length=8, choices=Counting.choices, default=Counting.SUM)
    best_n = models.PositiveSmallIntegerField(default=20, validators=[MinValueValidator(1)])

    def __str__(self):
        return f"{self.stage}: {self.count_mode} (best {self.best_n})"

    def clean(self):
        super().clean()
        if self.stage_id:
            _validate_run_stage(self.stage)


class RescuePublishing(models.Model):
    """What the public sees of one Rescue league's runs, set on the Ranking page's Runs tab:
    the scores of the rounds listed in ``RescuePublishedRound`` (nothing is public by default),
    shown as points or normalized per normalization group (``score_display``), and which run of
    a round counts when a team has several (``rerun_rule``). The rerun rule holds for the
    internal stage ranking too, so both agree. The overall ranking is published with
    ``core.League.final_ranking_published_at``.
    """

    class Display(models.TextChoices):
        POINTS = "points", "Points"
        NORMALIZED = "normalized", "Normalized"

    class Rerun(models.TextChoices):
        BEST = "best", "Best run counts"
        LAST = "last", "Last run counts"

    league = models.OneToOneField(
        "core.League", on_delete=models.CASCADE, related_name="rescue_publishing"
    )
    score_display = models.CharField(max_length=10, choices=Display.choices, default=Display.POINTS)
    rerun_rule = models.CharField(max_length=4, choices=Rerun.choices, default=Rerun.BEST)

    def __str__(self):
        return f"{self.league}: {self.score_display}, {self.rerun_rule}"


class RescuePublishedRound(models.Model):
    """The scores of ``round`` in ``stage`` are public (see ``RescuePublishing``)."""

    stage = models.ForeignKey(
        "core.Stage", on_delete=models.CASCADE, related_name="rescue_published_rounds"
    )
    round = models.ForeignKey(RescueRound, on_delete=models.CASCADE, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["stage", "round"], name="rescue_published_round_stage_round_uniq"
            ),
        ]

    def __str__(self):
        return f"{self.stage}: {self.round.name}"


from rescue.rules.models import (  # noqa: E402
    RescueRuleSet,
    RescueRuleSetVersion,
    RescueStageRules,
)

# Technical Challenge feature — model physically lives in
# rescue/technical_challenge.py (alongside its view), per the migration
# plan's file layout. The bare import registers it for migration autodetection.
from rescue.technical_challenge import RescueTechnicalChallengeScore  # noqa: E402, F401

for _model, _path, _options in (
    (RescueRound, "stage__league__tournament", {}),
    (RescueMap, "stage__league__tournament", {}),
    # ``version`` is the optimistic-lock counter bumped on every save; logging it is noise.
    (RescueRun, "stage__league__tournament", {"exclude_fields": ["version"]}),
    # Each assigned code is already logged on the run.
    (RescueRunCounter, "stage__league__tournament", {"exclude_fields": ["last_sequence"]}),
    (RunPerson, "run__stage__league__tournament", {}),
    (RescuePublishing, "league__tournament", {}),
    (RescuePublishedRound, "stage__league__tournament", {}),
    # NULL tournament: the site library, which is not audited (as the checklist library).
    (RescueRuleSet, "tournament", {"unscoped_rows": True}),
    (RescueRuleSetVersion, "rule_set__tournament", {"unscoped_rows": True}),
    (RescueStageRules, "stage__league__tournament", {}),
):
    audit_register(_model, tournament=_path, **_options)
