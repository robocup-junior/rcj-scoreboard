"""Advance, the one place that says whether a stage can be advanced into, and what the
step-by-step wizard writes along the way.

``advance_state`` is read by the league page's Advance link, by every wizard step and by the
one-click Advance, so the link never shows for something a step then refuses. The selection,
the cut line and its tie all come from ``auto_seed.selection_plan``, the same plan the seeding
itself follows. The wizard keeps no state of its own: the chosen teams and their seeds are the
target stage's entries.
"""

from dataclasses import dataclass, field

from django.db import transaction

from core.archive import TournamentArchived, lock_tournament
from core.models import Stage, StageEntry
from soccer.fixtures.common import actor_context
from soccer.fixtures.single_elim import is_planned_row
from soccer.fixtures.swiss import discard_unpaired_rounds
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match
from soccer.services.auto_seed import (
    AutoSeedError,
    ConfirmedCutSnapshot,
    SelectionPlan,
    auto_seed_from_source,
    no_results_message,
    selection_plan,
    source_played_matches,
    source_ranking,
)
from soccer.stages.intake import cut_place
from soccer.stages.run_state import CutInfo
from soccer.stages.run_state import IneligibilityReason as Reason


@dataclass
class AdvanceState:
    """Whether ``target`` can be advanced into now, and what the host is asked to confirm."""

    source: Stage | None
    rows: list = field(default_factory=list)
    cut: CutInfo | None = None
    under_supply: bool = False
    is_eligible: bool = False
    reason: str | None = None
    reason_copy: str = ""
    blocking_count: int = 0
    # The host's pick list: qualifiers pre-ticked, everyone else tickable (never blocks).
    plan: SelectionPlan | None = None

    @property
    def cut_snapshot(self) -> ConfirmedCutSnapshot | None:
        """What a confirmed tie at the cut must match; ``None`` when the cut is clean."""
        return self.plan.snapshot if self.plan is not None else None

    @property
    def tie_at_cut(self) -> bool:
        return self.cut_snapshot is not None

    def block(self, reason: Reason, copy: str) -> AdvanceState:
        self.reason = reason.value
        self.reason_copy = copy
        return self


def advance_state(target: Stage) -> AdvanceState:
    config = getattr(target, "soccer_config", None)
    source = config.seed_source_stage if config else None
    state = AdvanceState(source=source)

    if config is None:
        return state.block(Reason.TARGET_NO_CONFIG, "Target stage has no SoccerStageConfig.")
    if target.stage_type == STAGE_TYPE_SINGLE_ELIM and config.se_bracket_size is None:
        return state.block(Reason.TARGET_NO_BRACKET_SIZE, "Target stage has no bracket size set.")
    if source is None:
        return state.block(Reason.TARGET_NO_SEED_SOURCE, "Target stage has no seed source.")
    if source.league_id != target.league_id:
        return state.block(
            Reason.TARGET_SOURCE_INVARIANTS_BROKEN, "Source and target are in different leagues."
        )
    # A bracket planned ahead (rows without teams) is filled by Advance.
    if any(not is_planned_row(m) for m in Match.objects.filter(stage=target)):
        return state.block(
            Reason.TARGET_HAS_MATCHES, "Target already has fixtures. Cannot re-advance."
        )
    if target.entries.filter(
        status__in=[StageEntry.Status.ADVANCED, StageEntry.Status.ELIMINATED]
    ).exists():
        return state.block(
            Reason.TARGET_HAS_PIPELINE_ENTRIES, "Target already has advanced/eliminated entries."
        )
    if target.entries.filter(frozen_at__isnull=False).exists():
        return state.block(
            Reason.TARGET_FROZEN,
            "Target has locked teams. Delete all matches of the target stage first.",
        )

    # Swiss rounds planned ahead and never paired are not outstanding: advancing drops them.
    state.blocking_count = (
        Match.objects.filter(stage=source, is_bye=False, status=Match.Status.SCHEDULED)
        .exclude(stage_round__isnull=False, stage_round__paired_at__isnull=True)
        .count()
    )
    if state.blocking_count:
        return state.block(
            Reason.SOURCE_INCOMPLETE,
            f"Source stage has {state.blocking_count} matches outstanding.",
        )
    if not source_played_matches(source).exists():
        return state.block(Reason.SOURCE_NO_RESULTS, no_results_message(source, target))

    try:
        plan = selection_plan(target, source)
    except AutoSeedError as exc:
        return state.block(Reason.TARGET_SOURCE_INVARIANTS_BROKEN, str(exc))
    state.plan = plan
    state.rows = plan.rows
    # Fewer qualifiers than places never blocks: the host picks replacements or continues.
    state.under_supply = bool(plan.note)
    ticked = tuple(row.team.pk for row in plan.suggested)
    state.cut = CutInfo(
        capacity=plan.capacity or len(ticked),
        qualifying_team_ids=ticked,
        nonqualifying_team_ids=tuple(row.team.pk for row in plan.rows if row.team.pk not in ticked),
        tied_team_ids=tuple(t.pk for t in plan.tied_run) if plan.snapshot else (),
        tie_at_cut=plan.snapshot is not None,
        line_after=cut_place(config, plan.capacity) if plan.capacity else None,
    )
    state.is_eligible = True
    return state


def tie_rows(plan: SelectionPlan) -> list[dict]:
    """The teams level at the cut, with what separates them and whether the plan seeds them.

    One shape for the Reset tie page and the wizard's Teams step.
    """
    snapshot = plan.snapshot
    if snapshot is None:
        return []
    withdrawn = set(
        plan.source.entries.filter(status=StageEntry.Status.WITHDRAWN).values_list(
            "team_id", flat=True
        )
    )
    return [
        {
            "team": row.team,
            "points": row.points,
            "goal_diff": row.goal_diff,
            "h2h_points": row.h2h_points,
            "h2h_goal_diff": row.h2h_goal_diff,
            "rank": row.rank,
            # Exactly the teams the confirm seeds (withdrawn ones are left out).
            "qualifies_for_target": row.team.pk in snapshot.qualifying_ids,
            "is_withdrawn": row.team.pk in withdrawn,
        }
        for row in plan.rows
        if row.team.pk in snapshot.tied_ids
    ]


# --- the wizard's writes: the stage's own entries are its state ---------------------------


def active_entries(target: Stage) -> list[StageEntry]:
    return list(
        target.entries.select_related("team")
        .filter(status=StageEntry.Status.ACTIVE)
        .order_by("seed", "id")
    )


@dataclass(frozen=True)
class SelectionSaved:
    count: int
    #: False when the ticked teams were already the stage's teams: nothing was written, so a
    #: seed order the host set earlier is kept.
    changed: bool
    #: True when seeds the host set by hand were kept for the teams that stayed in.
    kept_manual_seeds: bool = False


def save_team_selection(target: Stage, selected_team_ids, *, actor=None) -> SelectionSaved:
    """Step "Teams": make the ticked teams the stage's entries, seeded by the source ranking.

    The same write as the one-click Advance (``auto_seed_from_source``: archive lock, audit
    entries, the stage's own refusals). Teams that are already the stage's teams are left
    alone, with their seeds.
    """
    ids = [int(i) for i in dict.fromkeys(selected_team_ids)]
    current = active_entries(target)
    if current and {e.team_id for e in current} == set(ids):
        return SelectionSaved(len(current), changed=False)
    # Seeds the host set by hand survive a change of the team set: the teams that stay in keep
    # their order. Seeds that are just the ranking order are recomputed with the new set.
    keep_order = None
    if current and [e.team_id for e in current] != ranked_order(target, current):
        keep_order = [e.team_id for e in current if e.team_id in set(ids)]
    # The source's planned Swiss rounds stay until Generate: the host may still leave.
    result = auto_seed_from_source(
        target,
        actor=actor,
        selected_team_ids=ids,
        keep_seed_order=keep_order,
        discard_planned_rounds=False,
    )
    return SelectionSaved(len(result.entries), changed=True, kept_manual_seeds=bool(keep_order))


def discard_source_planned_rounds(target: Stage, *, actor=None) -> int:
    """After Generate: the source's Swiss rounds that were planned ahead and never paired go
    (stage ended early), one audit entry each. Returns the number of matches deleted."""
    with transaction.atomic(), actor_context(actor):
        try:
            lock_tournament(target.league.tournament_id)
        except TournamentArchived as exc:
            raise AutoSeedError(str(exc)) from exc
        locked = Stage.objects.select_for_update().get(pk=target.pk)
        config = getattr(locked, "soccer_config", None)
        if config is None or config.seed_source_stage_id is None:
            return 0
        source = Stage.objects.select_for_update().get(pk=config.seed_source_stage_id)
        return discard_unpaired_rounds(source)


def ranked_order(target: Stage, entries: list[StageEntry]) -> list[int]:
    """Team ids of ``entries`` in source-ranking order (teams outside the source last)."""
    config = target.soccer_config
    rows = source_ranking(config.seed_source_stage, target)
    rank = {row.team.pk: row.rank for row in rows}
    return [
        e.team_id
        for e in sorted(entries, key=lambda e: (rank.get(e.team_id) is None, rank.get(e.team_id)))
    ]


def save_seed_order(target: Stage, ordered_team_ids, *, actor=None) -> int:
    """Step "Seeding": number the stage's active entries 1..n in ``ordered_team_ids`` order.

    Per-row saves, so the audit log records each changed seed; refuses once the stage has
    fixtures or frozen entries (use Unfreeze for those). Returns how many seeds changed.
    """
    with transaction.atomic(), actor_context(actor):
        try:
            lock_tournament(target.league.tournament_id)
        except TournamentArchived as exc:
            raise AutoSeedError(str(exc)) from exc
        locked = Stage.objects.select_for_update().get(pk=target.pk)
        if locked.entries.filter(frozen_at__isnull=False).exists() or any(
            not is_planned_row(m) for m in Match.objects.filter(stage=locked)
        ):
            raise AutoSeedError(
                "This stage already has fixtures, so its seeds can no longer be changed here. "
                "Delete all matches of this stage first if you want to generate them again."
            )
        entries = {
            e.team_id: e
            for e in locked.entries.select_for_update().filter(status=StageEntry.Status.ACTIVE)
        }
        order = list(dict.fromkeys(int(i) for i in ordered_team_ids))
        if set(order) != set(entries):
            raise AutoSeedError("The team list changed meanwhile. Open the step again.")
        changed = 0
        for seed, team_id in enumerate(order, start=1):
            entry = entries[team_id]
            if entry.seed != seed:
                entry.seed = seed
                entry.save(update_fields=["seed"])
                changed += 1
        return changed


# --- placement hand-off ---------------------------------------------------------------------


@dataclass(frozen=True)
class PlacementSummary:
    total: int
    placed: int

    @property
    def unplaced(self) -> int:
        return self.total - self.placed

    @property
    def keeps_planned_times(self) -> bool:
        """Some matches already have a time (a bracket planned ahead was filled by Generate)."""
        return self.placed > 0


def placement_summary(stage: Stage) -> PlacementSummary:
    matches = Match.objects.filter(stage=stage, is_bye=False)
    return PlacementSummary(
        total=matches.count(), placed=matches.filter(scheduled_start__isnull=False).count()
    )
