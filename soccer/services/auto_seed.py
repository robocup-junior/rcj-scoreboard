"""Seed a single-elim stage's entries from the source stage's standings (no fixtures)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple

from django.db import transaction
from django.utils import timezone

from core.models import Stage, StageEntry, Team
from soccer import standings
from soccer.fixtures.common import actor_context
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match, SoccerStageConfig

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from core.models import User
    from soccer.standings import Row

_SOURCE_STATUSES = [StageEntry.Status.ACTIVE, StageEntry.Status.WITHDRAWN]


class AutoSeedError(Exception):
    """Host-facing failure; the message is shown verbatim."""


class AutoSeedTieAtCut(AutoSeedError):
    """The fallback decided qualification at the cut; the host must confirm."""

    def __init__(self, tied_teams: list[Team], cut_position: int, source_rows: list[Row]):
        self.tied_teams = tied_teams
        self.cut_position = cut_position
        self.source_rows = source_rows
        names = ", ".join(t.name for t in tied_teams)
        super().__init__(
            f"Tie at qualification cut ({cut_position}): {names}. "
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
    lo = n - 1
    while lo > 0 and _sporting_key(rows[lo - 1]) == key:
        lo -= 1
    hi = n
    while hi + 1 < len(rows) and _sporting_key(rows[hi + 1]) == key:
        hi += 1
    run = rows[lo : hi + 1]
    if not any(r.resolved_by_fallback for r in run):
        return []
    return [r.team for r in run]


def auto_seed_from_source(
    target_stage: Stage,
    *,
    confirm_cut: ConfirmedCutSnapshot | None = None,
    actor: User | None = None,
) -> AutoSeedResult:
    """Replace ``target_stage``'s entries with the source's top-N by standings.

    Raises ``AutoSeedTieAtCut`` when the fallback decided the cut and ``confirm_cut``
    does not match the live snapshot exactly.
    """
    with transaction.atomic(), actor_context(actor):
        target = Stage.objects.select_for_update().get(pk=target_stage.pk)
        config = _target_config(target)
        # Target is locked first everywhere, so target-then-source ordering cannot deadlock.
        source = Stage.objects.select_for_update().get(pk=config.seed_source_stage_id)
        _assert_source_invariants(target, source)
        _assert_target_empty(target)
        n_open = Match.objects.filter(stage=source, status=Match.Status.SCHEDULED).count()
        if n_open:
            raise AutoSeedError(
                f"Source stage {source.name!r} has {n_open} scheduled match(es); "
                f"finish or cancel them before seeding."
            )
        _lock_source(source)

        rows = standings.compute(source)
        if [row.rank for row in rows] != list(range(1, len(rows) + 1)):
            raise AutoSeedError(
                "standings.compute() returned rows out of rank order "
                "(expected 1..N, got something else). Auto-seed refuses "
                "to seed a bracket from an unordered standings list."
            )
        n, a = config.se_bracket_size, len(rows)
        if a < n:
            logger.error(
                "Auto-seed supply short: target=%s source=%s N=%d A=%d", target.pk, source.pk, n, a
            )
            raise AutoSeedError(
                f"Target stage needs N={n} teams but source stage has A={a} "
                f"available. Options: shrink the target bracket, reactivate "
                f"a withdrawn source entry, or populate the remaining slots "
                f"manually."
            )

        tied_run = _detect_cut_tie(rows, n=n)
        if tied_run:
            live = ConfirmedCutSnapshot(
                cut_position=n,
                tied_ids=frozenset(t.pk for t in tied_run),
                qualifying_ids=frozenset(r.team.pk for r in rows[:n]),
            )
            if confirm_cut != live:
                raise AutoSeedTieAtCut(tied_teams=tied_run, cut_position=n, source_rows=rows)

        entries = _replace_target_entries(target, rows[:n])
        locked_config = SoccerStageConfig.objects.select_for_update().get(pk=config.pk)
        locked_config.auto_seeded_at = timezone.now()
        locked_config.save(update_fields=["auto_seeded_at"])
        logger.info(
            "Auto-seed: target=%s source=%s N=%d A=%d tied_at_cut=%d confirmed=%s actor=%s",
            target.pk,
            source.pk,
            n,
            a,
            len(tied_run),
            confirm_cut is not None,
            getattr(actor, "username", None),
        )
        return AutoSeedResult(entries=entries, tied_at_cut=tied_run)


def _target_config(target):
    if target.stage_type != STAGE_TYPE_SINGLE_ELIM:
        raise AutoSeedError(
            f"Auto-seed v1 supports single_elim targets only "
            f"(stage {target.name!r} has stage_type={target.stage_type!r})."
        )
    config = getattr(target, "soccer_config", None)
    if config is None:
        raise AutoSeedError(f"Stage {target.name!r} has no SoccerStageConfig.")
    if config.se_bracket_size is None:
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
    n = Match.objects.filter(stage=target).count()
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
    team_ids = list(
        source.entries.filter(status__in=_SOURCE_STATUSES).values_list("team_id", flat=True)
    )
    if team_ids:
        list(Team.objects.select_for_update().filter(pk__in=team_ids).order_by("pk"))


def _replace_target_entries(target, top_rows):
    """Wholesale delete + ``bulk_create`` (no per-row audit); re-checks the league invariant."""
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
    return list(target.entries.select_related("team").order_by("seed", "id"))
