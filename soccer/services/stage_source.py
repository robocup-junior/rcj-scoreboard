"""Where a stage's teams come from, and whether its entries still match (#374).

The first stage of a league takes the league's teams. A later stage takes the teams that
advanced from the stage before it, seeded by that stage's ranking (its ``seed_source_stage``,
or the previous stage when no source was linked). Read-only: nothing here writes.
"""

from dataclasses import dataclass

from django.db.models import Max

from core.models import League, Stage, StageEntry, StageRound, Team
from soccer.models import STAGE_TYPE_SWISS, Match
from soccer.services.auto_seed import (
    AutoSeedError,
    candidate_rows,
    capacity_for,
    preview_auto_seed,
    selection_plan,
    source_played_matches,
    source_ranking,
)
from soccer.stages.intake import take


@dataclass(frozen=True)
class SourceStatus:
    """``notice`` is ``None`` when the entries match their source."""

    source_name: str
    notice: str | None
    can_reset: bool
    is_league_source: bool
    label: str


def reset_label(
    source_name: str, count: int | None, *, filled: bool, league_source: bool = False
) -> str:
    """The name of the Fixtures action that fills the stage from its source (#374).

    An empty stage adds its teams; a filled one replaces them with the top ``count``. The
    league source never replaces: it only adds the league teams that are missing.
    """
    if league_source and filled:
        return f"Add missing teams from {source_name}…"
    if filled and not league_source:
        if count:
            return f"Replace teams with the top {count} from {source_name}…"
        return f"Replace teams from {source_name}…"
    if count:
        return f"Add all {count} teams from {source_name}"
    return f"Add teams from {source_name}"


def previous_stage(stage: Stage) -> Stage | None:
    return Stage.objects.filter(league=stage.league, order__lt=stage.order).order_by("order").last()


def default_source(stage: Stage) -> Stage | None:
    """The stage seeding ``stage``: its linked source, else the stage before it. A Rescue
    stage has no implied source: its teams come from the league."""
    config = getattr(stage, "soccer_config", None)
    if config is not None and config.seed_source_stage_id is not None:
        return config.seed_source_stage
    if stage.league.league_type == League.Type.RESCUE:
        return None
    return previous_stage(stage)


def source_has_results(source: Stage) -> bool:
    """No scheduled match left, and at least one result to rank by (an early end is allowed)."""
    matches = source_played_matches(source)
    return matches.exists() and not matches.filter(status=Match.Status.SCHEDULED).exists()


def source_is_complete(source: Stage) -> bool:
    """Every planned round has results (a Swiss stage with rounds left is not complete)."""
    if not source_has_results(source):
        return False
    if source.stage_type == STAGE_TYPE_SWISS:
        config = getattr(source, "soccer_config", None)
        planned = config.swiss_rounds if config else None
        if planned and StageRound.objects.filter(stage=source).count() < planned:
            return False
    return True


def _planned_count(stage: Stage, source: Stage) -> int | None:
    """How many teams the reset would seed, as its confirmation page lists them."""
    try:
        return len(preview_auto_seed(stage, source).seeded_rows)
    except AutoSeedError:
        return None


def _expected_qualifiers(stage: Stage, source: Stage):
    rows = source_ranking(source, stage)
    candidates = candidate_rows(stage.stage_type, source, rows)
    config = getattr(stage, "soccer_config", None)
    capacity = capacity_for(
        stage.stage_type, config.se_bracket_size if config else None, config, candidates
    )
    return take(config, candidates, capacity), capacity


def source_status(stage: Stage) -> SourceStatus | None:
    """The source notice for the Fixtures page, or ``None`` for a stage without teams to source."""
    source = default_source(stage)
    entered = {
        team_id: status for team_id, status in stage.entries.values_list("team_id", "status")
    }
    filled = bool(entered)
    if source is None:
        league_ids = set(stage.league.teams.values_list("pk", flat=True))
        missing = league_ids - set(entered)
        notice = None
        if missing:
            notice = f"{len(league_ids) - len(missing)} of {len(league_ids)} teams from "
            notice += f"{stage.league.abbrev} are entered."
        label = reset_label(stage.league.abbrev, len(league_ids), filled=filled, league_source=True)
        return SourceStatus(stage.league.abbrev, notice, True, True, label)

    can_reset = source_has_results(source)
    if not source_is_complete(source):
        notice = f"Teams come from {source.name} once it's complete (Advance fills this list)."
        label = reset_label(source.name, None, filled=filled)
        return SourceStatus(source.name, notice, can_reset, False, label)

    expected_rows, capacity = _expected_qualifiers(stage, source)
    label = reset_label(source.name, _planned_count(stage, source), filled=filled)
    if len(expected_rows) < capacity:
        notice = (
            f"Fewer qualify than planned: {source.name} has {len(expected_rows)} team"
            f"{'s' if len(expected_rows) != 1 else ''} for the {capacity} places this stage "
            "takes. Review them before you continue."
        )
        return SourceStatus(source.name, notice, can_reset, False, label)
    expected = {row.team.pk for row in expected_rows}
    present = set(entered)
    notice = None
    if present != expected:
        if present < expected:
            notice = f"{len(present)} of {capacity} teams from {source.name} are entered."
        else:
            notice = f"Teams differ from the {capacity} that qualified from {source.name}."
    return SourceStatus(source.name, notice, can_reset, False, label)


@dataclass(frozen=True)
class ResetDiff:
    """What the Fixtures reset would change, as team names."""

    added: list[str]
    reactivated: list[str]
    removed: list[str]
    reseeded: list[tuple[str, int | None, int | None]]
    clears_groups: bool = False

    @property
    def is_empty(self) -> bool:
        return not (self.added or self.reactivated or self.removed or self.reseeded)


def league_reset_diff(stage: Stage) -> ResetDiff:
    """First stage: add missing league teams and re-activate withdrawn ones; keep the rest."""
    entries = list(stage.entries.select_related("team"))
    entered = {e.team_id for e in entries}
    added = [t.name for t in stage.league.teams.exclude(pk__in=entered).order_by("name")]
    reactivated = sorted(e.team.name for e in entries if e.status == StageEntry.Status.WITHDRAWN)
    return ResetDiff(added, reactivated, [], [])


def stage_reset_diff(stage: Stage, plan) -> ResetDiff:
    """Later stage: the entries are replaced wholesale by the plan's seeded rows."""
    entries = {e.team_id: e for e in stage.entries.select_related("team")}
    seeded = {row.team.pk: seed for seed, row in enumerate(plan.seeded_rows, start=1)}
    names = {row.team.pk: row.team.name for row in plan.seeded_rows}
    added = [names[pk] for pk in seeded if pk not in entries]
    removed = sorted(e.team.name for pk, e in entries.items() if pk not in seeded)
    reactivated = sorted(
        e.team.name
        for pk, e in entries.items()
        if pk in seeded and e.status == StageEntry.Status.WITHDRAWN
    )
    reseeded = [
        (names[pk], entries[pk].seed, seed)
        for pk, seed in seeded.items()
        if pk in entries and entries[pk].seed != seed
    ]
    return ResetDiff(
        added,
        reactivated,
        removed,
        reseeded,
        clears_groups=any(e.group for e in entries.values()),
    )


def expected_team_ids(stage: Stage):
    """Ids of the teams that qualified for ``stage`` from its source, or ``None`` when unknown
    (no source, or the source is not complete)."""
    source = default_source(stage)
    if source is None or not source_is_complete(source):
        return None
    expected_rows, _capacity = _expected_qualifiers(stage, source)
    return {row.team.pk for row in expected_rows}, source


@dataclass(frozen=True)
class ChangedQualifiers:
    """The teams that qualified for ``stage`` are not the ones in it, after a result of
    ``source`` was corrected."""

    stage: Stage
    source: Stage
    missing: list[Team]
    #: The stage's active teams that did not qualify.
    extra: list[Team]


def changed_qualifiers(stages) -> list[ChangedQualifiers]:
    """For each of ``stages`` (with their ``soccer_config``) whose source got a result after the
    teams entered it: the teams that Advance would take now and that are not in it.

    Without such a result nothing is compared, so teams that somebody picked by hand raise
    nothing, and the ranking is computed only where there is something to find. Teams that are
    level at the cut and withdrawn ones are left out: a person decided about those.
    """
    by_pk = {stage.pk: stage for stage in stages}
    source_of = {
        stage.pk: config.seed_source_stage_id
        for stage in stages
        if (config := getattr(stage, "soccer_config", None)) and config.seed_source_stage_id
    }
    if not source_of:
        return []
    entered = dict(
        StageEntry.objects.filter(stage__in=source_of)
        .order_by()
        .values_list("stage_id")
        .annotate(Max("entered_at"))
    )
    reported = dict(
        Match.objects.filter(
            stage__in={source_of[pk] for pk in entered}, status__in=Match.REPORTED_STATUSES
        )
        .order_by()
        .values_list("stage_id")
        .annotate(Max("reported_at"))
    )
    found = []
    for pk, last_entered in entered.items():
        last_reported = reported.get(source_of[pk])
        if last_reported is None or last_reported <= last_entered:
            continue
        stage = by_pk[pk]
        source = stage.soccer_config.seed_source_stage
        if not source_is_complete(source):
            continue
        try:
            plan = selection_plan(stage, source)
        except AutoSeedError:
            continue
        entries = list(stage.entries.select_related("team"))
        present = {entry.team_id for entry in entries}
        level = {team.pk for team in plan.tied_run}
        qualified = {row.team.pk for row in plan.suggested}
        missing = [
            row.team
            for row in plan.suggested
            if row.team.pk not in present and row.team.pk not in level
        ]
        if missing:
            extra = [
                entry.team
                for entry in entries
                if entry.status == StageEntry.Status.ACTIVE
                and entry.team_id not in qualified
                and entry.team_id not in level
            ]
            found.append(ChangedQualifiers(stage, source, missing, extra))
    return found
