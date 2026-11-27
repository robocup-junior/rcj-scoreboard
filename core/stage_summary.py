"""What each stage's fixtures look like: counts, Swiss rounds, what is scored.

Read by the league page, the stage views and the to-do engine (``core.setup.todo``).
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

from django.db.models.functions import Coalesce

from core.models import StageRound
from soccer.fixtures.single_elim import bracket_round_count
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
    MatchReferee,
)
from soccer.publish.snapshot import row_has_changes


@dataclass
class FixtureSummary:
    match_count: int
    #: Total rounds the stage runs: ``swiss_rounds`` for Swiss, bracket rounds for knockout.
    round_count: int | None
    # Counted like soccer.stages.run_state's Progress header: byes excluded,
    # cancelled matches in neither bucket.
    reported_count: int = 0
    outstanding_count: int = 0
    # Swiss only: rounds generated so far, and non-bye matches generated / planned
    # across all ``swiss_rounds`` rounds (later rounds assume the latest round's size).
    current_round: int | None = None
    generated_match_count: int | None = None
    planned_match_count: int | None = None
    # Timing, for the to-do list (#386): non-bye scheduled matches without a start time,
    # the earliest start of any match, and the earliest start among those not yet scored.
    unscheduled_count: int = 0
    # Publication (2026-11-03): non-bye, non-cancelled matches still internal (staff only).
    unpublished_count: int = 0
    # Published matches whose working values differ from what is published (2026-11-04).
    changed_count: int = 0
    first_start: datetime | None = None
    oldest_unscored_start: datetime | None = None

    @property
    def rounds_left(self) -> int:
        """Swiss rounds still to generate; 0 for every other stage type."""
        if self.current_round is None or self.round_count is None:
            return 0
        # _swiss_fields never plans fewer rounds than were generated.
        return self.round_count - self.current_round

    @property
    def round_reported(self) -> bool:
        """Every generated match has a result (cancelled ones are closed out)."""
        return self.reported_count > 0 and self.outstanding_count == 0

    @property
    def round_plan_unknown(self) -> bool:
        """A Swiss stage whose round count is missing (its config row was deleted)."""
        return self.current_round is not None and self.round_count is None

    @property
    def is_complete(self) -> bool:
        """Every round is generated and reported; Swiss needs all ``swiss_rounds`` rounds."""
        return self.round_reported and not self.rounds_left and not self.round_plan_unknown

    @property
    def can_end_early(self) -> bool:
        """Swiss rounds remain, but nothing is scheduled and something was reported."""
        return bool(self.rounds_left) and self.round_reported

    @property
    def progress_total(self) -> int:
        """Denominator for "N/M done": the planned matches where known."""
        return self.planned_match_count or self.match_count


def _se_round_count(rows) -> int | None:
    """Bracket rounds; the third-place match shares the final's round."""
    # Split on the first colon only: labels such as "R16:3" contain another.
    labels = [row["code"].partition(":")[2] for row in rows if row["code"] and ":" in row["code"]]
    return bracket_round_count(labels) or None


def _rr_round_count(rows) -> int | None:
    # Derived from the generated matches rather than the mutable rr_legs
    # config, so a post-freeze config edit cannot shift the displayed count.
    group_teams = defaultdict(set)
    for row in rows:
        if row["home_team_id"] is not None and row["away_team_id"] is not None:
            group_teams[row["group"]].update((row["home_team_id"], row["away_team_id"]))
    sizes = {len(teams) for teams in group_teams.values()}
    if len(sizes) != 1:
        return None
    n = sizes.pop()
    if n < 2:
        return None
    legs, remainder = divmod(len(rows), len(group_teams) * n * (n - 1) // 2)
    if remainder or legs not in (1, 2):
        return None
    return legs * (n if n % 2 else n - 1)


def _swiss_fields(stage, played, round_ids, planned=()) -> dict:
    """Swiss summary fields from the stage's non-bye rows and ``[round_id, ...]`` by index.

    ``round_ids`` are the paired rounds, ``played`` their rows; ``planned`` are the
    pairing-pending rows of rounds planned ahead (#378).
    """
    current = len(round_ids)
    config = getattr(stage, "soccer_config", None)
    configured = (config.swiss_rounds if config else None) or None
    planned_rounds = max(current, configured or 0)
    latest = round_ids[-1] if round_ids else None
    per_round = sum(row["stage_round_id"] == latest for row in played)
    # Rounds with no rows yet (a stage that was not planned ahead) assume the latest size.
    rows_per_round = len(planned) + len(played)
    unplanned_rounds = max(
        planned_rounds - current - len({r["stage_round_id"] for r in planned}), 0
    )
    return {
        # Unknown (not "the generated rounds") when the config row is missing.
        "round_count": planned_rounds if configured else None,
        "current_round": current,
        "generated_match_count": len(played),
        "planned_match_count": rows_per_round + unplanned_rounds * per_round,
    }


def _summarise(stage, rows, round_ids, planned_round_ids=frozenset()) -> FixtureSummary:
    planned = [row for row in rows if row["stage_round_id"] in planned_round_ids]
    rows = [row for row in rows if row["stage_round_id"] not in planned_round_ids]
    played = [row for row in rows if not row["is_bye"]]
    fields = {"round_count": None}
    if stage.stage_type == STAGE_TYPE_SWISS:
        fields = _swiss_fields(stage, played, round_ids, planned)
    elif stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        fields["round_count"] = _se_round_count(rows)
    elif stage.stage_type == STAGE_TYPE_ROUND_ROBIN:
        fields["round_count"] = _rr_round_count(rows)
    return FixtureSummary(
        match_count=len(rows),
        reported_count=sum(row["status"] in Match.REPORTED_STATUSES for row in played),
        outstanding_count=sum(row["status"] == Match.Status.SCHEDULED for row in played),
        unscheduled_count=sum(
            row["status"] == Match.Status.SCHEDULED and row["scheduled_start"] is None
            for row in played
        ),
        unpublished_count=sum(
            row["visibility"] != "published" and row["status"] != Match.Status.CANCELLED
            for row in played
        ),
        changed_count=sum(row_has_changes(row) for row in played if "published_snapshot" in row),
        first_start=min(
            (row["scheduled_start"] for row in played if row["scheduled_start"]), default=None
        ),
        oldest_unscored_start=min(
            (
                row["scheduled_start"]
                for row in played
                if row["status"] == Match.Status.SCHEDULED and row["scheduled_start"]
            ),
            default=None,
        ),
        **fields,
    )


def fixture_summaries(stages, *, with_changes: bool = True) -> dict[int, FixtureSummary]:
    """``{stage_id: summary}`` for stages with matches, in two queries however many stages.

    ``with_changes=False`` skips the published snapshots and the referee assignments they hold
    (``changed_count`` stays 0): only the staff to-do list reads the count, so a visitor's
    league page does not load a JSON column per match for it.

    The stages may belong to several leagues (the dashboard's to-do list reads a whole
    tournament at once).
    """
    stages = list(stages)
    stage_ids = [stage.id for stage in stages]
    rows_by_stage = defaultdict(list)
    for row in (
        Match.objects.filter(stage_id__in=stage_ids)
        .annotate(
            effective_duration=Coalesce(
                "duration",
                "stage__league__schedule_overrides__match_duration",
                "stage__league__tournament__schedule_template__default_match_duration",
            )
        )
        .values(
            "effective_duration",
            "id",
            "stage_id",
            "stage_round_id",
            "code",
            "group",
            "home_team_id",
            "away_team_id",
            "status",
            "is_bye",
            "scheduled_start",
            "visibility",
            *(("published_snapshot",) if with_changes else ()),
            "duration",
            "field_id",
            "home_placeholder",
            "away_placeholder",
            "hide_placeholders",
        )
    ):
        rows_by_stage[row["stage_id"]].append(row)
    # The snapshot holds the referee assignments (V8-10): only published rows need them.
    if with_changes and any(
        row["visibility"] == "published" for rows in rows_by_stage.values() for row in rows
    ):
        referees = defaultdict(list)
        for match_id, referee_id, role in MatchReferee.objects.filter(
            match__stage_id__in=stage_ids, match__visibility="published"
        ).values_list("match_id", "referee_id", "role"):
            referees[match_id].append([referee_id, role])
        for rows in rows_by_stage.values():
            for row in rows:
                row["referees"] = sorted(referees[row["id"]])
    round_ids_by_stage = defaultdict(list)
    planned_ids_by_stage = defaultdict(set)
    for stage_id, round_id, paired_at in (
        StageRound.objects.filter(stage_id__in=stage_ids)
        .order_by("index")
        .values_list("stage_id", "id", "paired_at")
    ):
        if paired_at is None:
            planned_ids_by_stage[stage_id].add(round_id)
        else:
            round_ids_by_stage[stage_id].append(round_id)
    return {
        stage.id: _summarise(
            stage,
            rows_by_stage[stage.id],
            round_ids_by_stage[stage.id],
            planned_ids_by_stage[stage.id],
        )
        for stage in stages
        if rows_by_stage.get(stage.id)
    }


def next_stage_ready(summary) -> bool:
    """A source stage can seed a next stage once every planned round has results."""
    return summary is not None and summary.is_complete
