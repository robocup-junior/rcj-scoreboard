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

from core.activity.audit import audit_register
from rescue.constants import (
    RESCUE_STAGE_TYPE_LINE,
    RESCUE_STAGE_TYPE_MAZE,
    RESCUE_STAGE_TYPE_SIMULATION,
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

    ``definition`` holds the ``rcj-rescue-map`` document (``rescue.maps.format``, version 2).
    The UI never needs SQL to address a single tile, so it stays JSON per the migration plan's
    JSON-vs-column rule. A map has no time: the limit is a rule (the rule graph's Time input).
    """

    stage = models.ForeignKey("core.Stage", on_delete=models.CASCADE, related_name="rescue_maps")
    name = models.CharField(max_length=120)
    width = models.PositiveSmallIntegerField(default=4, validators=[MinValueValidator(1)])
    length = models.PositiveSmallIntegerField(default=4, validators=[MinValueValidator(1)])
    height = models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(1)])
    is_finished = models.BooleanField(default=False)
    live_victims = models.PositiveSmallIntegerField(default=2, validators=[MinValueValidator(0)])
    dead_victims = models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(0)])
    definition = models.JSONField(default=dict, blank=True)
    #: The on-field check (D95): ``{"x,y,z": {"by": {"id", "name"}, "at": iso time}}`` for each tile
    #: someone has ticked. A map is ready (``is_finished``) only through a complete check.
    course_check = models.JSONField(default=dict, db_default={}, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["stage", "name"]
        constraints = [
            models.UniqueConstraint(fields=["stage", "name"], name="rescue_map_stage_name_uniq"),
        ]

    def __str__(self):
        return f"{self.stage}: {self.name}"

    def save(self, *args, **kwargs):
        """A changed ``definition`` makes the map a Draft again and clears its check (D95): the one
        place every edit passes through. The check page's own writes name their ``update_fields``."""
        if (
            self.pk
            and kwargs.get("update_fields") is None
            and (self.is_finished or self.course_check)
        ):
            stored = (
                type(self).objects.filter(pk=self.pk).values_list("definition", flat=True).first()
            )
            if stored != self.definition:
                self.is_finished, self.course_check = False, {}
        super().save(*args, **kwargs)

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
        #: The team did not come: a played run with score 0 and the run limit as time (``run_writes.set_no_show``).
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

    def save_judge_draft(self):
        """Store only ``judge_log``, without a new ``version``: a judge's draft is one write per
        tap, and staff must still be able to save the run being judged (their saves re-read it
        under the row lock, so none overwrites the draft)."""
        super().save(update_fields=["judge_log"])

    @property
    def reference(self):
        return f"{self.number} · {self.code}"

    @classmethod
    def first_code_held(cls, tournament_id, codes) -> str | None:
        """The first of ``codes`` that a run of the tournament holds. Matches and runs share the
        codes, and a run keeps its code when its league is renamed."""
        held = cls.objects.filter(tournament_id=tournament_id, code__in=codes)
        return held.order_by("code").values_list("code", flat=True).first()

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
                tournament_id=tournament_id, code__startswith=prefix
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
        the round form); with no round, the time limit of its stage's rules (the rule graph's
        Time input, else ``DEFAULT_LENGTH``), at least ``MIN_LENGTH``. The one rule for the
        calendar card, the move checks, clashes with calendar items and the team schedule. Select
        ``round`` with the run; a run with no round asks for its stage's rule set (one query)."""
        if self.round_id is not None:
            return self.length_with(None)
        from rescue.rules.service import time_limit

        return self.length_with(time_limit(self.stage_id) if self.stage_id else None)

    def length_with(self, limit: int | None) -> datetime.timedelta:
        """``length`` given the stage's time limit in seconds (``None``: it sets none), so a caller
        with many runs of a stage reads the rule set once."""
        if self.round_id is not None:
            return datetime.timedelta(minutes=self.round.slot_minutes)
        return max(
            self.MIN_LENGTH, datetime.timedelta(seconds=limit) if limit else self.DEFAULT_LENGTH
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
    """A person running a run, with their role on it (core.people.seats): the judge, as a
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


class RunNoteReview(models.Model):
    """The committee's decision about a run comment for the team's next judges
    (``rescue.team_notes``), as ``soccer.MatchNoteReview`` is for referees. No note and no
    condition is an explicit decision to carry nothing forward."""

    run = models.ForeignKey(RescueRun, on_delete=models.CASCADE, related_name="note_reviews")
    team = models.ForeignKey("core.Team", on_delete=models.CASCADE, related_name="+")
    reviewed_comment = models.TextField()
    note = models.TextField(blank=True)
    condition = models.ForeignKey(
        "inspection.InspectionCondition",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="+",
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    reviewed_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["run", "team"], name="rescue_note_review_per_team"),
        ]

    def __str__(self):
        return f"run {self.run.reference} · {self.team}"


class RescueRankingConfig(models.Model):
    """Per-stage run counting, set on the Ranking page's Runs tab: how many of a team's best
    runs count (``best_n``) and whether they are added up or averaged after normalizing per
    normalization group (``count_mode``). How the stage counts in the league's Overall ranking is
    in the league's Overall graph (``documents.graphs.overall``).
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


class RescueTileDesign(models.Model):
    """A Line tile: a drawing of shapes, its role (normal, start, end; D89,
    D101), the per-tile ``links`` to rule set inputs (``[{"input", "count"}]``) and the ``labels`` it
    is filtered by.

    ``stage`` NULL is the site library (edited by site admins, not audited: it has no tournament to
    log under); otherwise the row is one Line stage's own copy of a library tile (``source``, cleared
    when that row is deleted, as for element types) or a tile drawn on that stage, edited by whoever
    may configure the league. A map embeds the designs it uses: editing a row never changes a map.

    A tile that ships with the app has a ``bundled_id`` (the shipped file's stable id, never reused; the
    name is editable and nothing looks a tile up by it), the ``bundled_version`` it was loaded at and the
    ``bundled_hash`` of the content it was loaded with: a row whose content no longer hashes to it was
    edited by an admin and a later load leaves it alone (D91; :mod:`rescue.maps.tile_library.library`).

    A stage's copy remembers ``source_hash``, the hash of the library content it holds, so "Update
    from the site library" can tell a newer library tile; ``edited`` says someone changed the copy
    here, and an edited copy keeps its edits. ``lost_links`` are the links the stage's rules had no
    input for when they became none: the tile asks to be relinked.

    ``shapes`` are the drawing (coloured lines and areas, in tile millimetres); ``edges`` the points
    where its line meets the tile's edges, derived from them whenever the design is saved. A tile that
    was a picture once is a drawing with no shapes: it shows blank and can be redrawn. Rules:
    :mod:`rescue.maps.tile_library`.
    """

    class Kind(models.TextChoices):
        DRAWING = "drawing", "Drawing"

    class Role(models.TextChoices):
        NORMAL = "normal", "Normal"
        START = "start", "Start"
        END = "end", "End"

    stage = models.ForeignKey(
        "core.Stage",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="rescue_tile_designs",
    )
    source = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="copies"
    )
    #: The library tile's id this copy was made from. Unlike ``source`` it stays when that tile is
    #: deleted, so a map saved with the tile still finds the copy under the same palette id.
    origin = models.PositiveIntegerField(null=True, blank=True)
    name = models.CharField(max_length=120)
    kind = models.CharField(max_length=10, choices=Kind.choices)
    role = models.CharField(max_length=16, choices=Role.choices, default=Role.NORMAL)
    shapes = models.JSONField(default=list, blank=True)
    edges = models.JSONField(default=list, blank=True)
    links = models.JSONField(default=list, blank=True)
    lost_links = models.JSONField(default=list, blank=True)
    paths = models.JSONField(default=dict, blank=True)
    labels = models.JSONField(default=list, blank=True)
    edited = models.BooleanField(default=False)
    source_hash = models.CharField(max_length=64, blank=True)
    bundled_id = models.CharField(max_length=40, blank=True)
    bundled_version = models.PositiveIntegerField(default=0)
    bundled_hash = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["bundled_id"],
                condition=~models.Q(bundled_id=""),
                name="rescue_tiledesign_bundled_id_uniq",
            ),
            models.UniqueConstraint(
                fields=["stage", "name"],
                condition=models.Q(stage__isnull=False),
                name="rescue_tiledesign_stage_name_uniq",
            ),
            models.UniqueConstraint(
                fields=["name"],
                condition=models.Q(stage__isnull=True),
                name="rescue_tiledesign_library_name_uniq",
            ),
            models.UniqueConstraint(
                fields=["stage", "source"],
                condition=models.Q(stage__isnull=False, source__isnull=False),
                name="rescue_tiledesign_stage_source_uniq",
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def is_library(self) -> bool:
        return self.stage_id is None

    @property
    def builtin(self) -> bool:
        """Whether the tile ships with the app (it cannot be deleted)."""
        return bool(self.bundled_id)

    def clean(self):
        super().clean()
        from rescue.maps.tile_library import library

        library.check(self)


class RescueElementType(models.Model):
    """An element type of the element library (spec D60 to D64, schema :mod:`rescue.elements`).

    ``stage`` NULL is the site library (read by every stage, edited by site admins, not audited);
    otherwise the row belongs to one Line or Maze stage: its own copy of a site row (``source``,
    cleared when that row is deleted, as for rule sets) or a type made there, edited by whoever may
    configure the league. Another stage of the tournament keeps its own rows. A map embeds the types
    it uses (R8-2): a saved stage type is put into the stage's maps without judged runs.

    A copy remembers the library row it was last given (``source_hash``, the content hash of the
    row then; empty for a type made in the stage, or a copy known to be older than its row) and
    whether it was edited here since (``edited``), as the stage's tile copies do. The library has
    a newer version when the row's hash differs from ``source_hash``.

    ``document`` is the type in the schema (:func:`rescue.elements.schema.validate_type`); ``league``,
    ``group`` and ``name`` are columns copied from it by :meth:`set_document`, for the lists and the
    unique name. ``floor_change`` is built in (:data:`rescue.elements.schema.BUILTIN_TYPES`) and has
    no row.
    """

    class League(models.TextChoices):
        LINE = "line", "Rescue Line"
        MAZE = "maze", "Rescue Maze"

    stage = models.ForeignKey(
        "core.Stage",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="rescue_element_types",
    )
    source = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="copies"
    )
    source_hash = models.CharField(max_length=64, blank=True, default="")
    edited = models.BooleanField(default=False)
    league = models.CharField(max_length=4, choices=League.choices)
    group = models.CharField(max_length=120, blank=True)
    name = models.CharField(max_length=120)
    document = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["league", "group", "name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["stage", "league", "group", "name"],
                condition=models.Q(stage__isnull=False),
                name="rescue_elementtype_stage_name_uniq",
            ),
            models.UniqueConstraint(
                fields=["league", "group", "name"],
                condition=models.Q(stage__isnull=True),
                name="rescue_elementtype_library_name_uniq",
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def is_library(self) -> bool:
        return self.stage_id is None

    def set_document(self, document: dict) -> None:
        """Take ``document`` (already valid) and the columns that mirror it; the caller saves."""
        self.document = document
        self.league, self.group, self.name = document["league"], document["group"], document["name"]


from rescue.judge.models import (  # noqa: E402
    RescueJudgeScreen,
    RescueJudgeScreenTemplate,
    RunSignature,
)
from rescue.rules.models import (  # noqa: E402
    RescueRuleSet,
    RescueRuleSetVersion,
    RescueStageRules,
)


class RescueOverallOverride(models.Model):
    """An organizer's hand-set place for a team in a Rescue league's Overall ranking (RNK-021),
    set on the Ranking page's Overall tab. A run stage's place is a ``core.PlaceOverride``.

    The computed ranking is never changed; this row only changes the place shown, next to an
    "overridden" mark. A reason is required; deleting the row is "Reset to computed". Both are
    audit-logged (the reason is in the entry).
    """

    league = models.ForeignKey(
        "core.League", on_delete=models.CASCADE, related_name="rescue_overall_overrides"
    )
    team = models.ForeignKey(
        "core.Team", on_delete=models.CASCADE, related_name="rescue_overall_overrides"
    )
    place = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    reason = models.CharField(max_length=200)
    set_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    set_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["league", "team"], name="rescue_overall_override_league_team"
            )
        ]

    def __str__(self):
        return f"RescueOverallOverride({self.league_id}, {self.team_id}, {self.place})"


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
    (
        RunNoteReview,
        "run__stage__league__tournament",
        {
            "mask_fields": ["reviewed_comment", "note"],
            "mask_callable": "core.activity.audit.redact_for_audit",
        },
    ),
    (RescuePublishing, "league__tournament", {}),
    (RescuePublishedRound, "stage__league__tournament", {}),
    # NULL tournament: the site library, which is not audited (as the checklist library).
    (RescueRuleSet, "tournament", {"unscoped_rows": True}),
    (RescueRuleSetVersion, "rule_set__tournament", {"unscoped_rows": True}),
    (RescueStageRules, "stage__league__tournament", {}),
    (RescueJudgeScreen, "stage__league__tournament", {}),
    # The drawn signature is a binary image: the entry says who signed, not the bytes.
    (
        RunSignature,
        "run__stage__league__tournament",
        {
            "exclude_fields": ["image"],
            "mask_fields": ["comment", "cannot_sign_reason", "withdrawn_reason"],
            "mask_callable": "core.activity.audit.redact_for_audit",
        },
    ),
    # NULL tournament: the site library of judge screen templates, which is not audited (as the
    # rule set library).
    (RescueJudgeScreenTemplate, "tournament", {"unscoped_rows": True}),
    (RescueOverallOverride, "league__tournament", {}),
    # NULL stage: the site element library, which is not audited (as the rule set library).
    (
        RescueElementType,
        "stage__league__tournament",
        {"unscoped_rows": True, "exclude_fields": ["source_hash"]},
    ),
    # NULL stage: the site tile library. ``edges`` is derived from the shapes, ``source_hash`` is
    # bookkeeping for "Update from the site library".
    (
        RescueTileDesign,
        "stage__league__tournament",
        {"unscoped_rows": True, "exclude_fields": ["edges", "source_hash"]},
    ),
):
    audit_register(_model, tournament=_path, **_options)
