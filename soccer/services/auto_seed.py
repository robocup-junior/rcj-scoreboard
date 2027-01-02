"""Seed a stage's entries (any type) from the source stage's standings (no fixtures)."""

import logging
from collections import Counter
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import NamedTuple

from auditlog.models import LogEntry
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from core.activity.audit import audit_context, created_changes, log_bulk
from core.archive import TournamentArchived, lock_tournament
from core.models import Stage, StageEntry, Team
from core.setup import wizard
from soccer.fixtures.common import actor_context, no_config_message
from soccer.fixtures.single_elim import is_planned_row
from soccer.fixtures.swiss import discard_unpaired_rounds
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    Match,
    SoccerStageConfig,
)
from soccer.results import stage_ranking as ranking
from soccer.results import standings
from soccer.stages.intake import capacity, cut_place, places, take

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
            _(
                "Tie at qualification cut (%(place)s): %(teams)s. "
                "Host must confirm before fixtures are seeded."
            )
            % {"place": self.cut_position, "teams": names}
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


def _is_grouped(source: Stage) -> bool:
    """A round-robin stage whose entries sit in groups (the wizard's group phase)."""
    return (
        source.stage_type == STAGE_TYPE_ROUND_ROBIN
        and source.entries.filter(group__isnull=False).exists()
    )


def _group_first(target: Stage | None) -> bool:
    """A knockout takes its teams tier by tier (the groups' winners, then the runners-up, then
    the best of the next place; S04), whatever an older save stored for it. Another receiver
    follows its intake: explicit best N uses overall standings; legacy/targetless callers keep
    group order."""
    if target is None or target.stage_type == STAGE_TYPE_SINGLE_ELIM:
        return True
    info = wizard.series_meta(target.league.tournament).get(str(target.pk), {})
    return info.get("intake") != "best_n"


def source_ranking(source: Stage, target: Stage | None = None):
    """The source's teams in the order they are seeded.

    A knockout is ranked by its bracket placement (``ranking.stage_ranking``: the third-place
    winner never outranks the losing finalist); any other stage by its standings. Rows of a
    knockout are renumbered to that order, and a row sharing the place of the one above it is
    marked ``resolved_by_fallback`` (level, as the tie at the cut is read from that flag).
    """
    if _is_grouped(source) and _group_first(target):
        return _grouped_ranking(source)
    rows = standings.compute(source)
    if source.stage_type != STAGE_TYPE_SINGLE_ELIM:
        return rows
    by_team = {row.team.pk: row for row in rows}
    place_of: dict[int, int] = {}
    display_place_of: dict[int, int | None] = {}
    ordered = []
    for placed in ranking.stage_ranking(source):
        row = by_team.get(placed.team.pk)
        if row is None or row.team.pk in place_of:
            continue
        place_of[row.team.pk] = placed.place if placed.place is not None else len(rows) + 1
        display_place_of[row.team.pk] = placed.place
        ordered.append(row)
    for row in rows:  # entries the bracket never placed rank last, in standings order
        if row.team.pk not in place_of:
            place_of[row.team.pk] = len(rows) + 1
            ordered.append(row)
    place_counts = Counter(p for p in display_place_of.values() if p is not None)
    previous = None
    for index, row in enumerate(ordered, start=1):
        row.rank = index
        row.place = display_place_of.get(row.team.pk)
        row.shared = row.place is not None and place_counts[row.place] > 1
        row.resolved_by_fallback = place_of[row.team.pk] == previous
        previous = place_of[row.team.pk]
    return ordered


def _grouped_ranking(source: Stage):
    """The rows of a group phase: every group ranked on its own, then the groups' firsts,
    seconds and so on one after the other, so "places 1..K x groups" are exactly the top K of
    each group. Within one place, the better record (points, goal difference, goals scored)
    goes first. Two rows of one place come from different groups, so nothing else compares
    them: rows with an equal place and record are level (marked ``resolved_by_fallback``), as
    only the team id orders them. The group's own flag stays in ``group_fallback`` (the tie
    inside a group is read from it, see ``_detect_group_cut_ties``)."""
    groups = sorted(
        set(source.entries.values_list("group", flat=True)), key=lambda g: (g is None, g)
    )
    if any(g is not None for g in groups):
        # A team added without a group has no place in any group's ranking; ``compute`` with
        # ``group=None`` would rank every team again (V5-6).
        groups = [g for g in groups if g is not None]
    place_in_group: dict[int, int] = {}
    rows = []
    for group in groups:
        for row in standings.compute(source, group=group):
            place_in_group[row.team.pk] = row.rank
            row.group_fallback = row.resolved_by_fallback
            rows.append(row)

    def record(r):
        return (place_in_group[r.team.pk], -r.points, -r.goal_diff, -r.goals_for)

    rows.sort(key=lambda r: (*record(r), r.team.pk))
    previous = None
    for index, row in enumerate(rows, start=1):
        row.rank = index
        row.resolved_by_fallback = record(row) == previous
        previous = record(row)
    return rows


def _detect_cut_tie(rows, *, n, fallback="resolved_by_fallback"):
    """Teams in the fallback-resolved run straddling ranks N / N+1, or ``[]`` if clean.

    A row is fallback-resolved when it was level with the row above on every criterion of the
    league's tiebreak order (#432), so the cut is a tie exactly when row N+1 is.
    """
    if len(rows) <= n or not getattr(rows[n], fallback):
        return []
    start = n - 1
    while start > 0 and getattr(rows[start], fallback):
        start -= 1
    end = n + 1
    while end < len(rows) and getattr(rows[end], fallback):
        end += 1
    return [r.team for r in rows[start:end]]


def _detect_group_cut_ties(rows, group_of, *, cut, across=()):
    """The tie at the cut *inside* a group phase: in some group, the last team above the cut
    and the first below it are level on the configured criteria and the fallback ordered them.

    The merged ranking of a group phase lists the groups' firsts, then their seconds, so
    ``_detect_cut_tie`` never sees two teams of one group side by side; this looks at each
    group on its own, cut after the teams it has above the cut (``cut / groups`` each, or one
    more for the groups whose next place makes it, e.g. 3 groups into 4).

    ``across`` is the tie between groups at the cut (``_detect_cut_tie`` on the merged
    ranking). Each of its teams stands for its group's place, so a team level with it inside
    its group is in the tie too, in the groups whose place falls below the cut as well (3 groups
    into 4, the runners-up level across groups: each group's runner-up may be the next team).
    Returns the teams of every such run, or ``[]``.
    """
    by_group: dict = {}
    for row in rows:
        by_group.setdefault(group_of[row.team.pk], []).append(row)
    above_cut = Counter(group_of[row.team.pk] for row in rows[:cut])
    level = {team.pk for team in across}
    tied = []
    for group, members in by_group.items():
        cuts = {above_cut[group]}
        for i, row in enumerate(members):
            if row.team.pk in level:
                cuts |= {i, i + 1}  # the places just above and below it in its group
        for n in sorted(cuts - {0}):
            tied += _detect_cut_tie(members, n=n, fallback="group_fallback")
    return tied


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


def capacity_for(stage_type: str, se_bracket_size, config, candidates: list) -> int:
    """How many teams a stage takes from its source (``soccer.stages.intake.capacity``)."""
    return capacity(stage_type, se_bracket_size, config, candidates)


def seed_candidates(target: Stage, source: Stage, rows: list[standings.Row]):
    return candidate_rows(target.stage_type, source, rows)


def target_capacity(target: Stage, source: Stage, candidates: list) -> int:
    config = target.soccer_config
    return capacity_for(target.stage_type, config.se_bracket_size, config, candidates)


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
    tied_run: list[Team] = field(default_factory=list)
    #: Names of group-phase teams left out of the ranking because they have no group (Q54 a).
    no_group: list[str] = field(default_factory=list)

    @property
    def seeded_rows(self) -> list[standings.Row]:
        """The pre-ticked rows: what a plain Advance or Reset to source seeds."""
        return self.suggested

    @property
    def suggested_ids(self) -> list[int]:
        return [row.team.pk for row in self.suggested]

    @property
    def note(self) -> str:
        places = self.capacity or len(self.suggested) + len(self.withdrawn_qualifiers)
        if self.withdrawn_qualifiers:
            return _(
                "%(places)s qualify, %(withdrawn)s withdrawn (%(teams)s): pick a replacement or "
                "continue with %(left)s."
            ) % {
                "places": places,
                "withdrawn": len(self.withdrawn_qualifiers),
                "teams": ", ".join(t.name for t in self.withdrawn_qualifiers),
                "left": len(self.suggested),
            }
        if self.capacity and len(self.suggested) < self.capacity:
            text = ngettext(
                "%(stage)s has %(count)s team for %(places)s places: pick others or continue "
                "with %(count)s.",
                "%(stage)s has %(count)s teams for %(places)s places: pick others or continue "
                "with %(count)s.",
                len(self.suggested),
            )
            return text % {
                "stage": self.source.name,
                "count": len(self.suggested),
                "places": self.capacity,
            }
        return ""

    @property
    def no_group_note(self) -> str:
        if not self.no_group:
            return ""
        return _("Not placed, no group: %(teams)s.") % {"teams": ", ".join(self.no_group)}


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
    rows = source_ranking(source, target)
    # One read of the entries for the withdrawn teams and the teams without a group.
    entries = list(source.entries.values_list("team_id", "status", "group", "team__name"))
    withdrawn = {
        team_id for team_id, status, _g, _n in entries if status == StageEntry.Status.WITHDRAWN
    }
    first, last = places(config)
    if target.stage_type == STAGE_TYPE_SINGLE_ELIM or last is not None:
        capacity = capacity_for(target.stage_type, config.se_bracket_size, config, rows)
        top = take(config, rows, capacity)
    else:
        capacity = None
        top = rows[first - 1 :]  # no last place: every team that still plays qualifies
    # An organizer's qualified / not qualified mark on the computed cut is followed here; Advance
    # still lets the host tick anyone.
    from soccer.results.place_overrides import qualify_forced

    forced = qualify_forced(source)
    if forced:
        top_ids = {row.team.pk for row in top}
        keep = [row for row in top if forced.get(row.team.pk, True)]
        added = [row for row in rows if forced.get(row.team.pk) and row.team.pk not in top_ids]
        top = sorted([*keep, *added], key=lambda row: row.rank)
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
    cut = cut_place(config, capacity) if capacity else 0
    # The cut falls on the source ranks as they are (a withdrawn qualifier is not replaced, see
    # ``suggested``), so the tie is looked for there, not after the withdrawn teams are removed.
    tied = _detect_cut_tie(rows, n=cut)
    if cut and _is_grouped(source) and _group_first(target):
        # The tie between groups and the one inside a group can overlap: show both.
        group_of = dict(source.entries.values_list("team_id", "group"))
        inside = _detect_group_cut_ties(rows, group_of, cut=cut, across=tied)
        rank = {row.team.pk: row.rank for row in rows}
        tied = sorted({t.pk: t for t in [*tied, *inside]}.values(), key=lambda t: rank[t.pk])
    snapshot = None
    if capacity and tied:
        snapshot = ConfirmedCutSnapshot(
            cut_position=cut,
            tied_ids=frozenset(t.pk for t in tied),
            qualifying_ids=frozenset(ticked),
        )
    no_group = []
    in_groups = source.stage_type == STAGE_TYPE_ROUND_ROBIN and any(
        g is not None for _t, _s, g, _n in entries
    )
    if in_groups and _group_first(target):
        # ``_grouped_ranking`` leaves these out; named in the pick list's order (by name).
        no_group = [name for name, _id in sorted((n, t) for t, _s, g, n in entries if g is None)]
    return SelectionPlan(
        target, source, config, rows, capacity, suggested, lost, choices, snapshot, tied, no_group
    )


def _resolve_selection(target, source, rows, selected_team_ids):
    """The host's ticked teams as seed rows: source teams in standings order, then the
    others by id. Raises ``AutoSeedError`` for a team outside the league or a count the
    target cannot take."""
    ids = list(dict.fromkeys(int(i) for i in selected_team_ids))
    teams = {t.pk: t for t in Team.objects.filter(pk__in=ids, league_id=target.league_id)}
    if missing := [i for i in ids if i not in teams]:
        raise AutoSeedError(
            _("Team(s) %(teams)s are not in %(league)s.")
            % {"teams": missing, "league": target.league.abbrev}
        )
    if len(ids) < 2:
        raise AutoSeedError(
            _("Pick at least 2 teams to advance into %(stage)s (%(count)s ticked).")
            % {"stage": target.name, "count": len(ids)}
        )
    config = target.soccer_config
    if target.stage_type == STAGE_TYPE_SINGLE_ELIM:
        from soccer.fixtures.single_elim import team_count_problem

        if len(ids) > config.se_bracket_size:
            raise AutoSeedError(
                _("%(count)s teams are ticked but the knockout takes %(size)s: untick %(extra)s.")
                % {
                    "count": len(ids),
                    "size": config.se_bracket_size,
                    "extra": len(ids) - config.se_bracket_size,
                }
            )
        if problem := team_count_problem(config.knockout_format, len(ids), config.se_bracket_size):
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


def preview_auto_seed(target_stage: Stage, source: Stage | None = None) -> SelectionPlan:
    """The plan ``auto_seed_from_source`` follows when the host changes nothing, without
    locks or writes. ``source`` stands in for a seed source that is not linked yet. A tie at
    the cut is reported on the plan (``plan.snapshot``), not raised."""
    return selection_plan(target_stage, source)


def auto_seed_from_source(
    target_stage: Stage,
    *,
    confirm_cut: ConfirmedCutSnapshot | None = None,
    actor=None,
    selected_team_ids=None,
    keep_seed_order=None,
    discard_planned_rounds=True,
) -> AutoSeedResult:
    """Replace ``target_stage``'s entries with the source's top-N by standings.

    ``selected_team_ids`` is the host's own selection (Advance): those teams advance, seeded
    by the source standings, whatever the supply or the cut; the tie confirm does not apply.
    ``keep_seed_order`` (team ids, only with a selection) puts those teams first in that
    order, so seeds the host set by hand survive; the other selected teams follow by rank.

    Raises ``AutoSeedTieAtCut`` when the fallback decided the cut and ``confirm_cut``
    does not match the live snapshot exactly.

    Swiss rounds the source planned ahead but will not play go with the seeding, unless
    ``discard_planned_rounds`` is off (the wizard's Teams step: they go when it generates).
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
        assert_source_has_results(source, target)
        _assert_target_empty(target)
        _lock_source(source)
        # Swiss rounds that were planned ahead but will not be played go (one entry each).
        if discard_planned_rounds:
            discard_unpaired_rounds(source)
        if selected_team_ids is None:
            # The host changed nothing: the pre-ticked set (a tie at the cut still needs
            # the host's confirmation).
            plan = selection_plan(target, source)
            if plan.snapshot is not None and confirm_cut != plan.snapshot:
                raise AutoSeedTieAtCut(
                    tied_teams=plan.tied_run, source_rows=plan.rows, snapshot=plan.snapshot
                )
            return _seed_selection(
                target, source, config, plan.suggested_ids, actor, tied_at_cut=plan.tied_run
            )
        return _seed_selection(
            target, source, config, selected_team_ids, actor, keep_seed_order=keep_seed_order
        )


def _seed_selection(
    target, source, config, selected_team_ids, actor, tied_at_cut=(), keep_seed_order=None
):
    _assert_source_settled(source)
    rows = source_ranking(source, target)
    # Mirrors run_state's SOURCE_STANDINGS_UNORDERED gate.
    if [row.rank for row in rows] != list(range(1, len(rows) + 1)):
        raise AutoSeedError(
            _(
                "standings.compute() returned rows out of rank order; auto-seed refuses "
                "to seed a stage from an unordered standings list."
            )
        )
    resolved = _resolve_selection(target, source, rows, selected_team_ids)
    if keep_seed_order:
        # Kept teams in their hand-set order; each new team is slotted in at the place its
        # source rank gives it (``resolved`` is in rank order), as far as the list reaches.
        by_team = {row.team.pk: row for row in resolved}
        slotted = [by_team[t] for t in keep_seed_order if t in by_team]
        kept = {row.team.pk for row in slotted}
        for position, row in enumerate(resolved):
            if row.team.pk not in kept:
                slotted.insert(min(position, len(slotted)), row)
        resolved = slotted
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
    return AutoSeedResult(entries=entries, tied_at_cut=list(tied_at_cut))


def source_played_matches(source):
    """The source's matches that can rank anyone: not byes, and not Swiss rounds planned ahead
    and never paired (advancing drops those)."""
    return Match.objects.filter(stage=source, is_bye=False).exclude(
        stage_round__isnull=False, stage_round__paired_at__isnull=True
    )


def no_results_message(source, target=None) -> str:
    """Host-facing sentence for a source nothing was played in."""
    if target is None:
        return _(
            "%(source)s has no results yet, so there is no ranking to advance from. "
            "Play it first, or add the teams to this stage by hand."
        ) % {"source": source.name}
    return _(
        "%(source)s has no results yet, so there is no ranking to advance from. "
        "Play it first, or add the teams to the %(target)s stage by hand."
    ) % {"source": source.name, "target": target.name}


def assert_source_has_results(source, target=None):
    """A source without a single match has no ranking: it would seed in start-number order.

    The same rule as the Reset button (``stage_source.source_has_results``): matches exist
    and none is still scheduled (an early end or cancelled matches are fine). The scheduled
    part is refused with its own message by ``_assert_source_settled``.
    """
    if not source_played_matches(source).exists():
        raise AutoSeedError(no_results_message(source, target))


def _assert_source_settled(source):
    n_open = (
        Match.objects.filter(stage=source, status=Match.Status.SCHEDULED)
        .exclude(stage_round__isnull=False, stage_round__paired_at__isnull=True)
        .count()
    )
    if n_open:
        raise AutoSeedError(
            _(
                "Source stage %(stage)s has %(count)s scheduled match(es); "
                "finish or cancel them before seeding."
            )
            % {"stage": repr(source.name), "count": n_open}
        )


def _target_config(target):
    config = getattr(target, "soccer_config", None)
    if config is None:
        raise AutoSeedError(no_config_message(target))
    if target.stage_type == STAGE_TYPE_SINGLE_ELIM and config.se_bracket_size is None:
        raise AutoSeedError(
            _("Stage %(stage)s has no se_bracket_size configured.") % {"stage": repr(target.name)}
        )
    if config.seed_source_stage_id is None:
        raise AutoSeedError(
            _("Stage %(stage)s has no seed_source_stage set; configure one before auto-seeding.")
            % {"stage": repr(target.name)}
        )
    return config


def _assert_source_invariants(target, source):
    if source.pk == target.pk:
        raise AutoSeedError(_("seed_source_stage cannot be the stage itself."))
    if source.league_id != target.league_id:
        raise AutoSeedError(
            _("seed_source_stage must belong to the same league as the target stage.")
        )
    if source.order >= target.order:
        raise AutoSeedError(
            _(
                "seed_source_stage must come before the target stage "
                "(source order %(source)s, target order %(target)s)."
            )
            % {"source": source.order, "target": target.order}
        )


def _assert_target_empty(target):
    """No matches, no pipeline-status entries, no frozen entries (those need the audited unfreeze)."""
    # Rows planned ahead (no teams) are filled in later by label, so they do not count.
    n = sum(not is_planned_row(m) for m in Match.objects.filter(stage=target))
    if n:
        raise AutoSeedError(
            _(
                "Target stage %(stage)s has %(count)s match row(s); "
                "reset fixtures before re-seeding."
            )
            % {"stage": repr(target.name), "count": n}
        )
    bad = set(
        target.entries.filter(
            status__in=[StageEntry.Status.ADVANCED, StageEntry.Status.ELIMINATED]
        ).values_list("status", flat=True)
    )
    if bad:
        raise AutoSeedError(
            _(
                "Target stage %(stage)s has entries with pipeline "
                "status(es) [%(statuses)s]; auto-seed refuses to replace them."
            )
            % {"stage": repr(target.name), "statuses": ", ".join(sorted(bad))}
        )
    frozen = target.entries.filter(frozen_at__isnull=False).count()
    if frozen:
        raise AutoSeedError(
            _(
                "Target stage %(stage)s has %(count)s frozen entry/entries; "
                "delete all matches of that stage before re-seeding so the audit trail is "
                "preserved."
            )
            % {"stage": repr(target.name), "count": frozen}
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
            _(
                "Refusing to seed: source contains team(s) from a different "
                "league than target (%(teams)s). Inspect source StageEntry rows."
            )
            % {"teams": names}
        )
    from soccer.stages.series import snake_groups

    info = wizard.series_meta(target.league.tournament).get(str(target.pk), {})
    teams = [row.team for row in top_rows]
    count = info.get("groups") if target.stage_type == STAGE_TYPE_ROUND_ROBIN else None
    pairs = snake_groups(teams, count) if count else [(team, None) for team in teams]
    target.entries.all().delete()
    StageEntry.objects.bulk_create(
        [
            StageEntry(
                stage=target, team=team, group=group, seed=i, status=StageEntry.Status.ACTIVE
            )
            for i, (team, group) in enumerate(pairs, start=1)
        ]
    )
    entries = list(target.entries.select_related("team").order_by("seed", "id"))
    log_bulk(entries, action=LogEntry.Action.CREATE, changes_for=created_changes)
    return entries


_CONFIRM_SALT = "soccer.auto_seed.cut_snapshot"
_CONFIRM_MAX_AGE_SECONDS = 3600


def _serialize_cut_snapshot(snapshot):
    """Signed token for a hidden field; sets are sorted so equal snapshots encode equally."""
    from django.core import signing

    return signing.dumps(
        {
            "cut": snapshot.cut_position,
            "tied": sorted(snapshot.tied_ids),
            "qual": sorted(snapshot.qualifying_ids),
        },
        salt=_CONFIRM_SALT,
    )


def _deserialize_cut_snapshot(token):
    """The ``ConfirmedCutSnapshot`` in ``token``, or ``None`` if missing/forged/expired/malformed."""
    from django.core import signing

    if not token:
        return None
    try:
        payload = signing.loads(token, salt=_CONFIRM_SALT, max_age=_CONFIRM_MAX_AGE_SECONDS)
    except signing.BadSignature:
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("cut"), int):
        return None
    tied, qual = payload.get("tied"), payload.get("qual")
    if not (isinstance(tied, list) and all(isinstance(x, int) for x in tied)):
        return None
    if not (isinstance(qual, list) and all(isinstance(x, int) for x in qual)):
        return None
    return ConfirmedCutSnapshot(
        cut_position=payload["cut"], tied_ids=frozenset(tied), qualifying_ids=frozenset(qual)
    )
