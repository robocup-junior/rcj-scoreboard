"""Seed a stage's entries (any type) from the source stage's standings (no fixtures)."""

import logging
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import NamedTuple

from auditlog.models import LogEntry
from django.db import transaction
from django.utils import timezone

from core.archive import TournamentArchived, lock_tournament
from core.audit import audit_context, created_changes, log_bulk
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
    # Rounds planned ahead and not paired yet will be discarded, so they are not "open".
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


@dataclass(frozen=True)
class QualifierChoice:
    """One team the host can tick: a source-stage team (with its rank) or another league team."""

    team: Team
    rank: int | None
    ticked: bool
    withdrawn: bool
    from_source: bool


@dataclass(frozen=True)
class SelectionPlan:
    """Who the host is asked to confirm: the qualifiers pre-ticked, everyone else tickable.

    The host's selection always decides who advances (``auto_seed_from_source(...,
    selected_team_ids=...)``). Under-supply never blocks: a withdrawn qualifier is simply
    not pre-ticked, with a note, and the host picks a replacement or continues with fewer.
    """

    target: Stage
    source: Stage
    config: SoccerStageConfig
    rows: list[standings.Row]
    capacity: int | None
    suggested: list[standings.Row]
    withdrawn_qualifiers: list[Team]
    choices: list[QualifierChoice] = field(default_factory=list)
    snapshot: ConfirmedCutSnapshot | None = None

    @property
    def suggested_ids(self) -> list[int]:
        return [row.team.pk for row in self.suggested]

    @property
    def note(self) -> str:
        places = self.capacity or len(self.suggested) + len(self.withdrawn_qualifiers)
        if self.withdrawn_qualifiers:
            names = ", ".join(t.name for t in self.withdrawn_qualifiers)
            k = len(self.withdrawn_qualifiers)
            return (
                f"{places} qualify, {k} withdrawn ({names}): pick a replacement or "
                f"continue with {len(self.suggested)}."
            )
        if self.capacity and len(self.suggested) < self.capacity:
            return (
                f"{self.source.name} has {len(self.suggested)} team"
                f"{'s' if len(self.suggested) != 1 else ''} for {self.capacity} places: pick "
                f"others or continue with {len(self.suggested)}."
            )
        return ""


def _withdrawn_ids(source: Stage) -> set[int]:
    return set(
        source.entries.filter(status=StageEntry.Status.WITHDRAWN).values_list("team_id", flat=True)
    )


def selection_plan(target: Stage, source: Stage | None = None) -> SelectionPlan:
    """The pre-ticked qualifiers and the pick list for ``target``; reads only, never refuses
    for supply. The top N by standings are ticked, minus withdrawn teams (no automatic
    replacement)."""
    config = getattr(target, "soccer_config", None)
    if source is None or config is None:
        config = _target_config(target)
        source = config.seed_source_stage
    _assert_source_invariants(target, source)
    rows = standings.compute(source)
    withdrawn = _withdrawn_ids(source)
    source_config = getattr(source, "soccer_config", None)
    if target.stage_type == STAGE_TYPE_SINGLE_ELIM:
        capacity = config.se_bracket_size
        top = rows[:capacity]
    elif source_config and source_config.num_qualifiers:
        capacity = source_config.num_qualifiers
        top = rows[:capacity]
    else:
        capacity = None
        top = rows  # no cut: every team that still plays qualifies
    suggested = [row for row in top if row.team.pk not in withdrawn]
    lost = [row.team for row in top if row.team.pk in withdrawn]
    ticked = {row.team.pk for row in suggested}
    choices = [
        QualifierChoice(row.team, row.rank, row.team.pk in ticked, row.team.pk in withdrawn, True)
        for row in rows
    ]
    in_source = {row.team.pk for row in rows}
    others = Team.objects.filter(league_id=target.league_id).exclude(pk__in=in_source)
    choices += [
        QualifierChoice(t, None, False, False, False) for t in others.order_by("name", "pk")
    ]
    tied = _detect_cut_tie([r for r in rows if r.team.pk not in withdrawn], n=capacity or 0)
    snapshot = None
    if capacity and tied:
        snapshot = ConfirmedCutSnapshot(
            cut_position=capacity,
            tied_ids=frozenset(t.pk for t in tied),
            qualifying_ids=frozenset(ticked),
        )
    return SelectionPlan(target, source, config, rows, capacity, suggested, lost, choices, snapshot)


def _resolve_selection(target, source, rows, selected_team_ids):
    """The host's ticked teams as seed rows: source teams in standings order, then the
    others by id. Raises ``AutoSeedError`` for a team outside the league or a count the
    target cannot take."""
    ids = list(dict.fromkeys(int(i) for i in selected_team_ids))
    teams = {t.pk: t for t in Team.objects.filter(pk__in=ids, league_id=target.league_id)}
    if missing := [i for i in ids if i not in teams]:
        raise AutoSeedError(f"Team(s) {missing} are not in {target.league.abbrev}.")
    if len(ids) < 2:
        raise AutoSeedError(
            f"Pick at least 2 teams to advance into {target.name} ({len(ids)} ticked)."
        )
    config = target.soccer_config
    if target.stage_type == STAGE_TYPE_SINGLE_ELIM:
        from soccer.fixtures.single_elim import team_count_problem

        if len(ids) > config.se_bracket_size:
            raise AutoSeedError(
                f"{len(ids)} teams are ticked but the knockout takes {config.se_bracket_size}: "
                f"untick {len(ids) - config.se_bracket_size}."
            )
        if problem := team_count_problem(config.knockout_format, len(ids)):
            raise AutoSeedError(problem)
    by_team = {row.team.pk: row for row in rows}
    ranked = [
        by_team[i] for i in sorted((i for i in ids if i in by_team), key=lambda i: by_team[i].rank)
    ]
    others = [
        SimpleNamespace(team=teams[i], rank=None)
        for i in sorted(i for i in ids if i not in by_team)
    ]
    return ranked + others


def _selection_audit(plan_rows, resolved, withdrawn, selected_ids):
    """What the host picked, against what was pre-ticked, for the audit entries."""
    return {
        "advance_selection": {
            "selected": [row.team.name for row in resolved],
            "selected_ids": [row.team.pk for row in resolved],
            "not_pre_ticked": [row.team.name for row in resolved if row.team.pk not in plan_rows],
            "unticked_qualifiers": [
                name for pk, name in plan_rows.items() if pk not in set(selected_ids)
            ],
            "outside_source": [row.team.name for row in resolved if row.rank is None],
            "withdrawn_picked": [row.team.name for row in resolved if row.team.pk in withdrawn],
        }
    }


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
    selected_team_ids=None,
) -> AutoSeedResult:
    """Replace ``target_stage``'s entries with the source's top-N by standings.

    ``selected_team_ids`` is the host's own selection (Advance): those teams advance, seeded
    by the source standings, whatever the supply or the cut; the tie confirm does not apply.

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
        if selected_team_ids is not None:
            return _seed_selection(target, source, config, selected_team_ids, actor)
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


def _seed_selection(target, source, config, selected_team_ids, actor):
    _assert_source_settled(source)
    rows = standings.compute(source)
    resolved = _resolve_selection(target, source, rows, selected_team_ids)
    suggestion = selection_plan(target, source)
    pre_ticked = {row.team.pk: row.team.name for row in suggestion.suggested}
    withdrawn = _withdrawn_ids(source)
    data = _selection_audit(pre_ticked, resolved, withdrawn, [row.team.pk for row in resolved])
    with audit_context(additional_data=data):
        entries = _replace_target_entries(target, resolved)
        config.auto_seeded_at = timezone.now()
        config.save(update_fields=["auto_seeded_at"])
    logger.info(
        "Auto-seed (host selection): target=%s source=%s selected=%d actor=%s",
        target.pk,
        source.pk,
        len(entries),
        getattr(actor, "username", None),
    )
    return AutoSeedResult(entries=entries, tied_at_cut=[])


def _assert_source_settled(source):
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
