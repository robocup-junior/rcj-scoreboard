"""Advance, the one place that says whether a stage can be advanced into, and what the
step-by-step wizard writes along the way.

``advance_state`` is read by the league page's Advance link, by every wizard step and by the
one-click Advance, so the link never shows for something a step then refuses. Its refusal and its
selection are the ones the seeding itself follows (``auto_seed.gate``, ``auto_seed.selection_plan``).
The wizard keeps no state of its own: the chosen teams and their seeds are the target stage's
entries.
"""

from dataclasses import dataclass

from django.db import transaction

from core.archive import TournamentArchived, lock_tournament
from core.models import Stage, StageEntry
from soccer.fixtures.common import actor_context
from soccer.fixtures.single_elim import drawn_matches
from soccer.fixtures.swiss import discard_unpaired_rounds
from soccer.models import Match
from soccer.services.auto_seed import (
    AutoSeedError,
    Refusal,
    SelectionPlan,
    auto_seed_from_source,
    gate,
    selection_plan,
    source_ranking,
)


@dataclass(frozen=True)
class AdvanceState:
    """Whether a stage can be advanced into now: the refusal, or the plan the host confirms."""

    source: Stage | None
    refusal: Refusal | None = None
    #: The host's pick list: qualifiers pre-ticked, everyone else tickable (never blocks).
    plan: SelectionPlan | None = None

    @property
    def is_eligible(self) -> bool:
        return self.refusal is None

    @property
    def reason(self) -> str | None:
        return self.refusal and self.refusal.reason

    @property
    def reason_copy(self) -> str:
        return self.refusal.message if self.refusal else ""

    @property
    def blocking_count(self) -> int:
        return self.refusal.outstanding if self.refusal else 0

    @property
    def under_supply(self) -> bool:
        """Fewer qualifiers than places: the host picks replacements or continues."""
        return self.plan is not None and bool(self.plan.note)


def advance_state(target: Stage) -> AdvanceState:
    config = getattr(target, "soccer_config", None)
    source = config.seed_source_stage if config else None
    if refusal := gate(target):
        return AdvanceState(source, refusal=refusal)
    return AdvanceState(source, plan=selection_plan(target))


def tie_rows(plan: SelectionPlan) -> list[dict]:
    """The teams level at the cut, with what separates them and whether the plan seeds them.

    One shape for the Reset tie page and the wizard's Teams step.
    """
    snapshot = plan.snapshot
    if snapshot is None:
        return []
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
            "is_withdrawn": row.team.pk in plan.found.withdrawn,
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
    entries = auto_seed_from_source(
        target,
        actor=actor,
        selected_team_ids=ids,
        keep_seed_order=keep_order,
        discard_planned_rounds=False,
    )
    return SelectionSaved(len(entries), changed=True, kept_manual_seeds=bool(keep_order))


def discard_source_planned_rounds(target: Stage, *, actor=None) -> None:
    """After Generate: the source's Swiss rounds that were planned ahead and never paired go
    (stage ended early), one audit entry each. The fixtures are written already, so an archive
    in between leaves the planned rounds where they are."""
    with transaction.atomic(), actor_context(actor):
        try:
            lock_tournament(target.league.tournament_id)
        except TournamentArchived:
            return
        locked = Stage.objects.select_for_update().get(pk=target.pk)
        config = getattr(locked, "soccer_config", None)
        if config is not None and config.seed_source_stage_id is not None:
            source = Stage.objects.select_for_update().get(pk=config.seed_source_stage_id)
            discard_unpaired_rounds(source)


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
        if (
            locked.entries.filter(frozen_at__isnull=False).exists()
            or drawn_matches(locked).exists()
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
