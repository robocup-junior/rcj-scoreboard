"""Seed a stage's entries (any type) from the source stage's standings (no fixtures)."""

import logging
from dataclasses import dataclass
from typing import NamedTuple

from auditlog.models import LogEntry
from django.db import transaction
from django.utils import timezone

from core.archive import TournamentArchived, lock_tournament
from core.audit import created_changes, log_bulk
from core.models import Stage, StageEntry, Team
from soccer import standings
from soccer.fixtures.common import actor_context
from soccer.fixtures.single_elim import is_planned_row
from soccer.fixtures.swiss import discard_unpaired_rounds
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match, SoccerStageConfig

logger = logging.getLogger(__name__)

_SOURCE_STATUSES = [StageEntry.Status.ACTIVE, StageEntry.Status.WITHDRAWN]


class AutoSeedError(Exception):
    """Host-facing failure; the message is shown verbatim."""


class AutoSeedTieAtCut(AutoSeedError):
    """The fallback decided qualification at the cut; the host must confirm."""

    def __init__(
        self,
        tied_teams: list[Team],
        source_rows: list[standings.Row],
        snapshot: ConfirmedCutSnapshot,
    ):
        self.tied_teams = tied_teams
        self.source_rows = source_rows
        self.snapshot = snapshot
        self.cut_position = snapshot.cut_position
        names = ", ".join(t.name for t in tied_teams)
        super().__init__(
            f"Tie at qualification cut ({self.cut_position}): {names}. "
            f"Host must confirm before fixtures are seeded."
        )


@dataclass(frozen=True)
class AutoSeedResult:
    entries: list[StageEntry]
    tied_at_cut: list[Team]


class ConfirmedCutSnapshot(NamedTuple):
    """What the host confirmed; seeding proceeds only if it still matches the live state.

    ``qualifying_ids`` matters because the same tied set can qualify a different subset
    when a team enters between modal render and confirm POST.
    """

    cut_position: int
    tied_ids: frozenset[int]
    qualifying_ids: frozenset[int]


def _sporting_key(row):
    return (row.points, row.goal_diff, row.h2h_points, row.h2h_goal_diff)


def _detect_cut_tie(rows, *, n):
    """Teams in the fallback-resolved run straddling ranks N / N+1, or ``[]`` if clean."""
    if len(rows) <= n:
        return []
    key = _sporting_key(rows[n - 1])
    if key != _sporting_key(rows[n]):
        return []
    # Ranked rows with an equal sporting key are always contiguous.
    run = [r for r in rows if _sporting_key(r) == key]
    if not any(r.resolved_by_fallback for r in run):
        return []
    return [r.team for r in run]


@dataclass(frozen=True)
class SeedPlan:
    """What seeding ``target`` from ``source`` would write; nothing is written to build it."""

    target: Stage
    source: Stage
    config: SoccerStageConfig
    rows: list[standings.Row]  # every seed candidate, in source rank order
    capacity: int
    tied_run: list[Team]
    snapshot: ConfirmedCutSnapshot | None  # the live snapshot a tie at the cut needs confirmed

    @property
    def seeded_rows(self) -> list[standings.Row]:
        return self.rows[: self.capacity]


def candidate_rows(stage_type: str, source: Stage, rows: list[standings.Row]):
    """The source rows that may be seeded into a stage of ``stage_type``.

    A bracket keeps withdrawn teams in its pool, as the host confirms them on the tie page;
    Swiss and round-robin targets only take teams still playing.
    """
    if stage_type == STAGE_TYPE_SINGLE_ELIM:
        return rows
    withdrawn = set(
        source.entries.filter(status=StageEntry.Status.WITHDRAWN).values_list("team_id", flat=True)
    )
    return [row for row in rows if row.team.pk not in withdrawn]


def capacity_for(stage_type: str, se_bracket_size, source: Stage, candidates: list) -> int:
    """How many teams a stage takes from ``source``.

    A bracket takes its bracket size. Any other stage takes the source's ``num_qualifiers``
    or, when that is unset, every candidate. (#378 will add a "how many qualify" setting.)
    """
    if stage_type == STAGE_TYPE_SINGLE_ELIM:
        return se_bracket_size
    source_config = getattr(source, "soccer_config", None)
    num_qualifiers = source_config.num_qualifiers if source_config else None
    return num_qualifiers or len(candidates)


def seed_candidates(target: Stage, source: Stage, rows: list[standings.Row]):
    return candidate_rows(target.stage_type, source, rows)


def target_capacity(target: Stage, source: Stage, candidates: list) -> int:
    return capacity_for(target.stage_type, target.soccer_config.se_bracket_size, source, candidates)


def _build_plan(target: Stage, source: Stage, config: SoccerStageConfig) -> SeedPlan:
    """Validate and rank; the caller holds the locks when it matters (``auto_seed_from_source``)."""
    _assert_source_invariants(target, source)
    _assert_target_empty(target)
    n_open = (
        Match.objects.filter(stage=source, status=Match.Status.SCHEDULED)
        .exclude(stage_round__isnull=False, stage_round__paired_at__isnull=True)
        .count()
    )
    if n_open:
        raise AutoSeedError(
            f"Source stage {source.name!r} has {n_open} scheduled match(es); "
            f"finish or cancel them before seeding."
        )
    rows = standings.compute(source)
    # Mirrors run_state's SOURCE_STANDINGS_UNORDERED gate.
    if [row.rank for row in rows] != list(range(1, len(rows) + 1)):
        raise AutoSeedError(
            "standings.compute() returned rows out of rank order; auto-seed refuses "
            "to seed a stage from an unordered standings list."
        )
    candidates = seed_candidates(target, source, rows)
    n, a = target_capacity(target, source, candidates), len(candidates)
    if a < n or n < 1:
        logger.error(
            "Auto-seed supply short: target=%s source=%s N=%d A=%d", target.pk, source.pk, n, a
        )
        raise AutoSeedError(
            f"Target stage needs N={n} teams but source stage has A={a} "
            f"available. Options: shrink the target bracket, reactivate "
            f"a withdrawn source entry, or populate the remaining slots "
            f"manually."
        )
    tied_run = _detect_cut_tie(candidates, n=n)
    snapshot = None
    if tied_run:
        snapshot = ConfirmedCutSnapshot(
            cut_position=n,
            tied_ids=frozenset(t.pk for t in tied_run),
            qualifying_ids=frozenset(r.team.pk for r in candidates[:n]),
        )
    return SeedPlan(target, source, config, candidates, n, tied_run, snapshot)


def preview_auto_seed(target_stage: Stage, source: Stage | None = None) -> SeedPlan:
    """The plan ``auto_seed_from_source`` would follow right now, without locks or writes.

    ``source`` stands in for a seed source that is not linked yet. Raises ``AutoSeedError``
    for the same refusals. A tie at the cut is reported on the plan (``plan.snapshot``),
    not raised.
    """
    config = getattr(target_stage, "soccer_config", None)
    if source is None or config is None:
        config = _target_config(target_stage)
        source = config.seed_source_stage
    return _build_plan(target_stage, source, config)


def auto_seed_from_source(
    target_stage: Stage,
    *,
    confirm_cut: ConfirmedCutSnapshot | None = None,
    actor=None,
) -> AutoSeedResult:
    """Replace ``target_stage``'s entries with the source's top-N by standings.

    Raises ``AutoSeedTieAtCut`` when the fallback decided the cut and ``confirm_cut``
    does not match the live snapshot exactly.
    """
    with transaction.atomic(), actor_context(actor):
        # The tournament row first, as every writer that locks it does; an archive that
        # committed after the view's check refuses (#213).
        try:
            lock_tournament(target_stage.league.tournament_id)
        except TournamentArchived as exc:
            raise AutoSeedError(str(exc)) from exc
        target = Stage.objects.select_for_update().get(pk=target_stage.pk)
        config = _target_config(target)
        # Target is locked first everywhere, so target-then-source ordering cannot deadlock.
        source = Stage.objects.select_for_update().get(pk=config.seed_source_stage_id)
        _assert_source_invariants(target, source)
        _assert_target_empty(target)
        n_open = (
            Match.objects.filter(stage=source, status=Match.Status.SCHEDULED)
            .exclude(stage_round__isnull=False, stage_round__paired_at__isnull=True)
            .count()
        )
        if n_open:
            raise AutoSeedError(
                f"Source stage {source.name!r} has {n_open} scheduled match(es); "
                f"finish or cancel them before seeding."
            )
        _lock_source(source)
        # Swiss rounds that were planned ahead but will not be played go (one entry each).
        discard_unpaired_rounds(source)
        plan = _build_plan(target, source, config)
        if plan.snapshot is not None and confirm_cut != plan.snapshot:
            raise AutoSeedTieAtCut(
                tied_teams=plan.tied_run, source_rows=plan.rows, snapshot=plan.snapshot
            )

        entries = _replace_target_entries(target, plan.seeded_rows)
        config.auto_seeded_at = timezone.now()
        config.save(update_fields=["auto_seeded_at"])  # through save(): auditlog logs it
        logger.info(
            "Auto-seed: target=%s source=%s N=%d A=%d tied_at_cut=%d confirmed=%s actor=%s",
            target.pk,
            source.pk,
            plan.capacity,
            len(plan.rows),
            len(plan.tied_run),
            confirm_cut is not None,
            getattr(actor, "username", None),
        )
        return AutoSeedResult(entries=entries, tied_at_cut=plan.tied_run)


def _target_config(target):
    config = getattr(target, "soccer_config", None)
    if config is None:
        raise AutoSeedError(f"Stage {target.name!r} has no SoccerStageConfig.")
    if target.stage_type == STAGE_TYPE_SINGLE_ELIM and config.se_bracket_size is None:
        raise AutoSeedError(f"Stage {target.name!r} has no se_bracket_size configured.")
    if config.seed_source_stage_id is None:
        raise AutoSeedError(
            f"Stage {target.name!r} has no seed_source_stage set; "
            f"configure one before auto-seeding."
        )
    return config


def _assert_source_invariants(target, source):
    if source.pk == target.pk:
        raise AutoSeedError("seed_source_stage cannot be the stage itself.")
    if source.league_id != target.league_id:
        raise AutoSeedError("seed_source_stage must belong to the same league as the target stage.")
    if source.order >= target.order:
        raise AutoSeedError(
            f"seed_source_stage must come before the target stage "
            f"(source order {source.order}, target order {target.order})."
        )


def _assert_target_empty(target):
    """No matches, no pipeline-status entries, no frozen entries (those need the audited unfreeze)."""
    # Rows planned ahead (no teams) are filled in later by label, so they do not count.
    n = sum(not is_planned_row(m) for m in Match.objects.filter(stage=target))
    if n:
        raise AutoSeedError(
            f"Target stage {target.name!r} has {n} match row(s); reset fixtures before re-seeding."
        )
    bad = set(
        target.entries.filter(
            status__in=[StageEntry.Status.ADVANCED, StageEntry.Status.ELIMINATED]
        ).values_list("status", flat=True)
    )
    if bad:
        raise AutoSeedError(
            f"Target stage {target.name!r} has entries with pipeline "
            f"status(es) [{', '.join(sorted(bad))}]; auto-seed refuses to replace them."
        )
    frozen = target.entries.filter(frozen_at__isnull=False).count()
    if frozen:
        raise AutoSeedError(
            f"Target stage {target.name!r} has {frozen} frozen entry/entries; "
            f"unfreeze the stage before re-seeding so the audit trail is "
            f"preserved."
        )


def _lock_source(source):
    """Lock the rows standings.compute() reads: entries, matches and (pk-ordered) teams."""
    list(source.entries.select_for_update().filter(status__in=_SOURCE_STATUSES))
    list(Match.objects.select_for_update().filter(stage=source))
    team_ids = source.entries.filter(status__in=_SOURCE_STATUSES).values_list("team_id", flat=True)
    list(Team.objects.select_for_update().filter(pk__in=list(team_ids)).order_by("pk"))


def _replace_target_entries(target, top_rows):
    """Wholesale delete + ``bulk_create`` (logged per row); re-checks the league invariant."""
    leagues = dict(
        Team.objects.filter(pk__in=[row.team.pk for row in top_rows]).values_list("pk", "league_id")
    )
    offenders = [row.team for row in top_rows if leagues.get(row.team.pk) != target.league_id]
    if offenders:
        names = ", ".join(t.name for t in offenders)
        raise AutoSeedError(
            f"Refusing to seed: source contains team(s) from a different "
            f"league than target ({names}). Inspect source StageEntry rows."
        )
    target.entries.all().delete()
    StageEntry.objects.bulk_create(
        [
            StageEntry(stage=target, team=row.team, seed=i, status=StageEntry.Status.ACTIVE)
            for i, row in enumerate(top_rows, start=1)
        ]
    )
    entries = list(target.entries.select_related("team").order_by("seed", "id"))
    log_bulk(entries, action=LogEntry.Action.CREATE, changes_for=created_changes)
    return entries
