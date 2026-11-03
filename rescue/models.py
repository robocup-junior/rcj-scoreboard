"""Rescue app models migrated from CMS slices.

Scope decisions (see the CMS migration plan, Phase 3a, Decisions D2/D3):

- ``RescueRound`` and ``RescueField`` are **tournament-scoped**, shared
  across every league and stage in a tournament. This matches the source
  CMS exactly: ``Round``/``Field`` there carry only a ``competition`` FK and
  a ``name`` -- no league or stage at all. The same "R1"/"F1" is reused by
  Line, Maze, and Simulation runs alike.
- ``RescueMap`` stays **stage-scoped**. Maps are genuinely per-league in the
  source (``lineMap.league``), and a Rescue league's "Main competition"
  stage is the natural owner of its maps in the target model.
"""

import secrets

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from core.audit import audit_register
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


def _generate_access_token():
    return secrets.token_urlsafe(32)


class RescueTeamProfile(models.Model):
    """Shared self-service access for one team: a single bearer token gates
    every team-portal surface (document submission, survey answers, cabinet
    read view) -- mirrors the source CMS's ``Team.document.token``, which is
    *not* document-specific despite its name (migration plan Phase 4/5,
    "Cross-cutting decision: one shared team self-service token").

    Unlike the source, the token can be regenerated (invalidating any
    previously-shared link) -- the source token is permanent, a real gap.
    """

    team = models.OneToOneField(
        "core.Team", on_delete=models.CASCADE, related_name="rescue_profile"
    )
    access_token = models.CharField(
        max_length=43, unique=True, db_index=True, default=_generate_access_token
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.team} portal"


class RescueLeagueConfig(models.Model):
    """Rescue-only settings for one ``core.League`` (league_type=RESCUE),
    kept in the rescue app the same way ``soccer.LeagueInspectionProfile``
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


class RescueRound(models.Model):
    """A named competition round (e.g. "R1"), shared across a tournament's
    Rescue leagues/stages. Mirrors the source CMS ``Round`` model exactly:
    no league/stage scope, just a unique name per tournament."""

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="rescue_rounds"
    )
    name = models.CharField(max_length=80)
    slot_minutes = models.PositiveSmallIntegerField(
        default=12,
        validators=[MinValueValidator(1), MaxValueValidator(480)],
        help_text=(
            "How long a run of this round takes on the schedule, in minutes. The schedule "
            "generator sets it; team events use it to see whether they overlap a run."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["tournament", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "name"], name="rescue_round_tournament_name_uniq"
            ),
        ]

    def __str__(self):
        return f"{self.tournament}: {self.name}"


class RescueField(models.Model):
    """A physical field/table, shared across a tournament's Rescue leagues
    and stages. Mirrors the source CMS ``Field`` model exactly: no league/
    stage scope, just a unique name per tournament."""

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="rescue_fields"
    )
    name = models.CharField(max_length=80)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["tournament", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "name"], name="rescue_field_tournament_name_uniq"
            ),
        ]

    def __str__(self):
        return f"{self.tournament}: {self.name}"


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


class RescueRun(models.Model):
    """One scheduled/scored Rescue Line, Maze, or Simulation run. ``map``
    is required for Line/Maze and always null for Simulation (source:
    ``models/simRun.js`` has no ``map`` field at all -- see
    ``MAP_STAGE_TYPES``)."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        READY = "ready", "Ready"
        RUNNING = "running", "Running"
        SCORED = "scored", "Scored"
        SIGNED = "signed", "Signed"
        CANCELLED = "cancelled", "Cancelled"

    stage = models.ForeignKey("core.Stage", on_delete=models.CASCADE, related_name="rescue_runs")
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
    field = models.ForeignKey(RescueField, on_delete=models.PROTECT, related_name="runs")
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
            "via rescue.judging's ported scoring engine. Empty when scored "
            "the plain manual way instead. Source: rcj-rescue-cms-1's "
            "persistent per-run tiles/LoPs/rescueOrder fields, consumed by "
            "helper/scoreCalculatorRules/2026.js."
        ),
    )
    external_ref = models.JSONField(
        default=dict,
        blank=True,
        help_text="Source-system identifiers, e.g. {'cms_run_id': ...} for CMS-imported runs.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["stage", "start_time", "id"]
        indexes = [
            models.Index(fields=["stage", "status"], name="rescue_run_stage_status_idx"),
            models.Index(fields=["stage", "start_time"], name="rescue_run_stage_start_idx"),
        ]

    def __str__(self):
        team = self.team.name if self.team_id else "Unassigned"
        return f"{self.stage}: {team}"

    @property
    def time_display(self):
        minutes, seconds = divmod(self.time_seconds, 60)
        return f"{minutes:02d}:{seconds:02d}"

    #: Statuses of a run that has not been played; such runs are not ranked.
    UNPLAYED_STATUSES = (Status.PENDING, Status.READY)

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
        if self.map_id and self.stage_id and self.map.stage_id != self.stage_id:
            raise ValidationError({"map": "Map must belong to the same stage as the run."})
        if self.round_id and tournament_id and self.round.tournament_id != tournament_id:
            raise ValidationError({"round": "Round must belong to the same tournament as the run."})
        if self.stage_id:
            if self.stage.stage_type in MAP_STAGE_TYPES and not self.map_id:
                raise ValidationError({"map": "Map is required for Line/Maze runs."})
            if self.stage.stage_type not in MAP_STAGE_TYPES and self.map_id:
                raise ValidationError({"map": "Simulation runs have no map."})


class RescueRankingConfig(models.Model):
    """Per-stage ranking settings (source: CMS ``competition.leagues[]``
    ``num``/``mode``/``disclose`` -- league-level config there, moved to
    stage-level here since scoreboard's Rescue maps/runs are already
    stage-scoped per Decision D3).

    All four source ranking modes are offered. ``GAMES_DOCUMENT_CHALLENGE``
    blends in a Technical Challenge score (source:
    ``getTechnicalChallengeScore``, ``rescue.technical_challenge.
    compute_league_technical_challenge_scores``) alongside the document review
    score. See ``rescue/ranking.py``.
    """

    class Mode(models.TextChoices):
        SUM_OF_BEST_N_GAMES = "SUM_OF_BEST_N_GAMES", "Sum of best N games"
        MEAN_OF_NORMALIZED_BEST_N_GAMES = (
            "MEAN_OF_NORMALIZED_BEST_N_GAMES",
            "Mean of normalized best N games",
        )
        MEAN_OF_NORMALIZED_BEST_N_GAMES_NORMALIZED_DOCUMENT = (
            "MEAN_OF_NORMALIZED_BEST_N_GAMES_NORMALIZED_DOCUMENT",
            "Mean of normalized best N games + document review (80/20)",
        )
        GAMES_DOCUMENT_CHALLENGE = (
            "GAMES_DOCUMENT_CHALLENGE",
            "Games + document review + technical challenge (60/20/20)",
        )

    stage = models.OneToOneField(
        "core.Stage", on_delete=models.CASCADE, related_name="rescue_ranking_config"
    )
    mode = models.CharField(max_length=60, choices=Mode.choices, default=Mode.SUM_OF_BEST_N_GAMES)
    best_n = models.PositiveSmallIntegerField(default=20, validators=[MinValueValidator(1)])
    disclose = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.stage}: {self.mode} (best {self.best_n})"

    def clean(self):
        super().clean()
        if self.stage_id:
            _validate_run_stage(self.stage)


# Cabinet feature — model physically lives in rescue/cabinet.py (alongside
# its views, per the migration plan's file layout), but Django's migration
# autodetector only scans models registered when this module loads. This
# bare import registers it; nothing else in this file references it.
from rescue.cabinet import CabinetFile  # noqa: E402, F401

# Document submission feature — models physically live in
# rescue/documents.py (alongside their views, per the migration plan's
# file layout). Same bare-import-for-migration-autodetection reason as
# the CabinetFile import above.
from rescue.documents import (  # noqa: E402
    DocumentConfig,
    DocumentFile,
    DocumentReview,
    DocumentReviewer,
    TeamDocument,
)

# Reservation / slot booking feature — models physically live in
# rescue/reservations.py (alongside their views, per the migration plan's
# file layout). Same bare-import-for-migration-autodetection reason as
# the CabinetFile/DocumentConfig imports above.
from rescue.reservations import (  # noqa: E402, F401
    RescueReservation,
    RescueReservationBooking,
    RescueReservationSlot,
)

# Document review (rubric blocks/questions/assignment) feature — models
# physically live in rescue/review.py (alongside their views, per the
# migration plan's file layout). Same bare-import-for-migration-
# autodetection reason as the CabinetFile/DocumentConfig imports
# above.
from rescue.review import (  # noqa: E402
    ReviewAssignment,
    ReviewBlock,
    ReviewQuestion,
)

# Survey / Questionnaire feature — models physically live in
# rescue/surveys.py (alongside their views, per the migration plan's file
# layout). Same bare-import-for-migration-autodetection reason as the
# CabinetFile/DocumentConfig/Reservation imports above.
from rescue.surveys import (  # noqa: E402, F401
    Survey,
    SurveyAnswer,
    SurveyFileAnswer,
)

# Technical Challenge feature — model physically lives in
# rescue/technical_challenge.py (alongside its view), per the migration
# plan's file layout. Same bare-import-for-migration-autodetection reason
# as the CabinetFile/DocumentConfig imports above.
from rescue.technical_challenge import RescueTechnicalChallengeScore  # noqa: E402, F401

audit_register(
    RescueTeamProfile,
    tournament="team__league__tournament",
    exclude_fields=["access_token"],  # a bearer secret: log that a link exists, not its value
)

for _model, _path in (
    # Team documents and their review (#402): the answers are logged in full (the old text
    # must stay available); the Activity page shows long values collapsed.
    (DocumentConfig, "tournament"),
    (TeamDocument, "profile__team__league__tournament"),
    (DocumentFile, "document__profile__team__league__tournament"),
    (DocumentReviewer, "league__tournament"),
    (DocumentReview, "document__profile__team__league__tournament"),
    (ReviewBlock, "league__tournament"),
    (ReviewQuestion, "review_block__league__tournament"),
    (ReviewAssignment, "review_block__league__tournament"),
    (RescueRound, "tournament"),
    (RescueField, "tournament"),
    (RescueMap, "stage__league__tournament"),
    (RescueRun, "stage__league__tournament"),
):
    audit_register(_model, tournament=_path)
