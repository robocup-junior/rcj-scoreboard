"""Seed a stage's entries (any type) from the source stage's standings (no fixtures)."""

import enum
import logging
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, replace
from itertools import chain
from types import SimpleNamespace
from typing import NamedTuple

from django.db import transaction
from django.utils import timezone

from core.activity.audit import audit_context, log_created
from core.archive import TournamentArchived, lock_tournament
from core.models import Stage, StageEntry, Team
from core.setup import wizard
from soccer.fixtures.common import actor_context
from soccer.fixtures.single_elim import drawn_matches, team_count_problem
from soccer.fixtures.swiss import discard_unpaired_rounds
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, Match
from soccer.results import stage_ranking as ranking
from soccer.results import standings
from soccer.results.place_overrides import qualify_forced
from soccer.stages.intake import (
    capacity,
    cut_place,
    places,
    snake_groups,
    take,
    takes_group_by_group,
)

logger = logging.getLogger(__name__)


class AutoSeedError(Exception):
    """Host-facing failure; the message is shown verbatim."""


class AutoSeedTieAtCut(AutoSeedError):
    """The fallback decided qualification at the cut of ``plan``; the host must confirm."""

    def __init__(self, plan: SelectionPlan):
        self.plan = plan
        names = ", ".join(t.name for t in plan.tied_run)
        super().__init__(
            f"Tie at qualification cut ({plan.snapshot.cut_position}): {names}. "
            f"Host must confirm before fixtures are seeded."
        )


class ConfirmedCutSnapshot(NamedTuple):
    """What the host confirmed; seeding proceeds only if it still matches the live state.

    ``qualifying_ids`` matters because the same tied set can qualify a different subset
    when a team enters between modal render and confirm POST.
    """

    cut_position: int
    tied_ids: frozenset[int]
    qualifying_ids: frozenset[int]


def source_ranking(
    source: Stage, target: Stage | None = None, rankings: ranking.Rankings | None = None
):
    """The source's teams in the order they are seeded.

    A knockout is ranked by its bracket placement (``ranking.stage_ranking``: the third-place
    winner never outranks the losing finalist); any other stage by its standings. Rows of a
    knockout are renumbered to that order, and a row sharing the place of the one above it is
    marked ``resolved_by_fallback`` (level, as the tie at the cut is read from that flag).
    """
    rankings = rankings or ranking.Rankings()
    tables = rankings.tables(source)
    if tables.by_group and takes_group_by_group(target):
        return _grouped_ranking(tables.by_group)
    rows = tables.overall
    if source.stage_type != STAGE_TYPE_SINGLE_ELIM:
        return rows
    rows = [replace(row) for row in rows]  # renumbered below; the tables stay as they are
    by_team = {row.team.pk: row for row in rows}
    place_of: dict[int, int] = {}
    display_place_of: dict[int, int | None] = {}
    ordered = []
    for placed in rankings.final(source).rows:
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
    held = standings.shared_places(display_place_of.values())
    previous = None
    for index, row in enumerate(ordered, start=1):
        row.rank = index
        row.place = display_place_of.get(row.team.pk)
        row.shared = row.place in held
        row.resolved_by_fallback = place_of[row.team.pk] == previous
        previous = place_of[row.team.pk]
    return ordered


def _grouped_ranking(by_group: dict[int, list[standings.Row]]):
    """The rows of a group phase: every group ranked on its own, then the groups' firsts,
    seconds and so on one after the other, so "places 1..K x groups" are exactly the top K of
    each group. Within one place, the better record (points, goal difference, goals scored)
    goes first. Two rows of one place come from different groups, so nothing else compares
    them: rows with an equal place and record are level (marked ``resolved_by_fallback``), as
    only the team id orders them. The group's own flag stays in ``group_fallback`` (the tie
    inside a group is read from it, see ``_detect_group_cut_ties``). A team without a group has no
    place in any group's ranking, so it is left out."""
    rows = [
        replace(row, group_fallback=row.resolved_by_fallback)
        for table in by_group.values()
        for row in table
    ]
    place_in_group = {row.team.pk: row.rank for row in rows}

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
    league's tiebreak order, so the cut is a tie exactly when row N+1 is.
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


@dataclass(frozen=True)
class Qualification:
    """Which teams qualify from a stage for the one after it, by the results alone.

    The one answer behind the marks on the standings page (``run_state``) and the teams Advance
    pre-ticks (``selection_plan``); both put the organizers' qualified / not qualified marks on
    top. A withdrawn team never qualifies, and nobody takes its place automatically.
    """

    #: The source's teams in the order they are seeded (``source_ranking``).
    rows: list[standings.Row]
    #: How many places the target takes; ``None`` for every team from the first place on.
    capacity: int | None
    #: The rows in those places, withdrawn teams included.
    top: list[standings.Row]
    withdrawn: frozenset[int]
    #: The last place taken (0 without a fixed number of places).
    cut: int
    #: Teams level at the cut, which only the forced order separates.
    tied: list[Team]
    #: Every group is ranked on its own and cut place by place, not in one table.
    by_group: bool
    #: Names of group-phase teams left out of ``rows`` because they have no group.
    no_group: list[str]

    @property
    def qualifying(self) -> list[standings.Row]:
        return [row for row in self.top if row.team.pk not in self.withdrawn]


def qualification(
    target: Stage, source: Stage, rankings: ranking.Rankings | None = None
) -> Qualification:
    """The teams ``target`` takes from ``source``. ``target`` needs its ``soccer_config``."""
    config = target.soccer_config
    rankings = rankings or ranking.Rankings()
    rows = source_ranking(source, target, rankings)
    by_group = bool(rankings.tables(source).by_group) and takes_group_by_group(target)
    # One read of the entries for the withdrawn teams and the teams without a group.
    entries = list(source.entries.values_list("team_id", "status", "group", "team__name"))
    first, last = places(config)
    if target.stage_type == STAGE_TYPE_SINGLE_ELIM or last is not None:
        count = capacity(target.stage_type, config.se_bracket_size, config, rows)
        top = take(config, rows, count)
        cut = cut_place(config, count)
    else:
        count, cut = None, 0
        top = rows[first - 1 :]  # no last place: every team that still plays qualifies
    # The cut falls on the source ranks as they are (a withdrawn qualifier is not replaced), so
    # the tie is looked for there, not after the withdrawn teams are removed.
    tied = _detect_cut_tie(rows, n=cut)
    no_group = []
    if by_group:
        if cut:
            # The tie between groups and the one inside a group can overlap: show both.
            group_of = {team_id: group for team_id, _s, group, _n in entries}
            inside = _detect_group_cut_ties(rows, group_of, cut=cut, across=tied)
            rank = {row.team.pk: row.rank for row in rows}
            tied = sorted({t.pk: t for t in [*tied, *inside]}.values(), key=lambda t: rank[t.pk])
        # ``_grouped_ranking`` leaves these out; named in the pick list's order (by name).
        no_group = [name for name, _id in sorted((n, t) for t, _s, g, n in entries if g is None)]
    return Qualification(
        rows=rows,
        capacity=count,
        top=top,
        withdrawn=frozenset(
            team_id for team_id, status, _g, _n in entries if status == StageEntry.Status.WITHDRAWN
        ),
        cut=cut,
        tied=tied,
        by_group=by_group,
        no_group=no_group,
    )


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
    found: Qualification
    suggested: list[standings.Row]
    withdrawn_qualifiers: list[Team]
    choices: list[QualifierChoice]

    @property
    def rows(self) -> list[standings.Row]:
        return self.found.rows

    @property
    def capacity(self) -> int | None:
        return self.found.capacity

    @property
    def tied_run(self) -> list[Team]:
        return self.found.tied

    @property
    def line_after(self) -> int | None:
        """The place the cut line is drawn after, as on ``run_state.CutInfo``."""
        return self.found.cut or None

    @property
    def suggested_ids(self) -> list[int]:
        """The pre-ticked teams in seed order: what a plain Advance or Reset to source seeds."""
        return [row.team.pk for row in self.suggested]

    @property
    def snapshot(self) -> ConfirmedCutSnapshot | None:
        """What a confirmed tie at the cut must match; ``None`` when the cut is clean."""
        if not (self.found.capacity and self.found.tied):
            return None
        return ConfirmedCutSnapshot(
            cut_position=self.found.cut,
            tied_ids=frozenset(t.pk for t in self.found.tied),
            qualifying_ids=frozenset(self.suggested_ids),
        )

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

    @property
    def no_group_note(self) -> str:
        if not self.found.no_group:
            return ""
        return f"Not placed, no group: {', '.join(self.found.no_group)}."


def selection_plan(target: Stage, source: Stage | None = None) -> SelectionPlan:
    """The one answer to "who advances into ``target``": the pre-ticked qualifiers and the pick
    list. Reads only, never refuses for supply or a tie at the cut (``plan.snapshot``). The top N
    by standings are ticked, minus withdrawn teams (no automatic replacement).

    ``source`` stands in for a seed source that is not linked yet. Raises ``AutoSeedError`` when
    the stages are not set up to follow each other.
    """
    if refusal := next(_setup_refusals(target, source), None):
        raise AutoSeedError(refusal.message)
    source = source or target.soccer_config.seed_source_stage
    found = qualification(target, source)
    rows, top, withdrawn = found.rows, found.top, found.withdrawn
    # An organizer's qualified / not qualified mark on the computed cut is followed here; Advance
    # still lets the host tick anyone.
    forced = qualify_forced(source)
    if forced:
        top_ids = {row.team.pk for row in top}
        keep = [row for row in top if forced.get(row.team.pk, True)]
        added = [row for row in rows if forced.get(row.team.pk) and row.team.pk not in top_ids]
        top = sorted([*keep, *added], key=lambda row: row.rank)
    suggested = [row for row in top if row.team.pk not in withdrawn]
    ticked = {row.team.pk for row in suggested}
    others = Team.objects.filter(league_id=target.league_id).exclude(
        pk__in=[row.team.pk for row in rows]
    )
    return SelectionPlan(
        target=target,
        source=source,
        found=found,
        suggested=suggested,
        withdrawn_qualifiers=[row.team for row in top if row.team.pk in withdrawn],
        choices=[
            QualifierChoice(
                row.team, row.rank, row.team.pk in ticked, row.team.pk in withdrawn, True
            )
            for row in rows
        ]
        + [QualifierChoice(t, None, False, False, False) for t in others.order_by("name", "pk")],
    )


# --- what stops a stage from being seeded ---------------------------------------------------


class Reason(enum.StrEnum):
    TARGET_NO_CONFIG = "target_no_config"
    TARGET_NO_BRACKET_SIZE = "target_no_bracket_size"
    TARGET_NO_SEED_SOURCE = "target_no_seed_source"
    TARGET_SOURCE_INVARIANTS_BROKEN = "target_source_invariants_broken"
    TARGET_HAS_MATCHES = "target_has_matches"
    TARGET_FROZEN = "target_frozen"
    SOURCE_INCOMPLETE = "source_incomplete"
    #: Nothing played, so nothing to rank.
    SOURCE_NO_RESULTS = "source_no_results"


class Refusal(NamedTuple):
    reason: Reason
    message: str  # for the host
    #: ``SOURCE_INCOMPLETE``: how many matches of the source are still to play.
    outstanding: int = 0


def gate(target: Stage, source: Stage | None = None) -> Refusal | None:
    """The first thing that stops ``target`` from being seeded from ``source`` (its seed source
    when not given), or ``None``: what the Advance pages show and what seeding raises."""
    return next(chain(_setup_refusals(target, source), _state_refusals(target, source)), None)


# Both are read for their first refusal only: every line may rely on the ones above it.


def _setup_refusals(target, source) -> Iterator[Refusal]:
    """How the two stages are set up."""
    config = getattr(target, "soccer_config", None)
    if config is None:
        yield Refusal(Reason.TARGET_NO_CONFIG, "Target stage has no SoccerStageConfig.")
    if target.stage_type == STAGE_TYPE_SINGLE_ELIM and config.se_bracket_size is None:
        yield Refusal(Reason.TARGET_NO_BRACKET_SIZE, "Target stage has no bracket size set.")
    source = source or config.seed_source_stage
    if source is None:
        yield Refusal(Reason.TARGET_NO_SEED_SOURCE, "Target stage has no seed source.")
    broken = Reason.TARGET_SOURCE_INVARIANTS_BROKEN
    if source.pk == target.pk:
        yield Refusal(broken, "seed_source_stage cannot be the stage itself.")
    if source.league_id != target.league_id:
        yield Refusal(broken, "Source and target are in different leagues.")
    if source.order >= target.order:
        yield Refusal(
            broken,
            f"seed_source_stage must come before the target stage "
            f"(source order {source.order}, target order {target.order}).",
        )


def _state_refusals(target, source) -> Iterator[Refusal]:
    """What is in the two stages now."""
    source = source or target.soccer_config.seed_source_stage
    # A bracket planned ahead (rows without teams) is filled by Advance.
    if drawn_matches(target).exists():
        yield Refusal(Reason.TARGET_HAS_MATCHES, "Target already has fixtures. Cannot re-advance.")
    if target.entries.filter(frozen_at__isnull=False).exists():
        yield Refusal(
            Reason.TARGET_FROZEN,
            "Target has locked teams. Delete all matches of the target stage first.",
        )
    played = source_played_matches(source)
    if outstanding := played.filter(status=Match.Status.SCHEDULED).count():
        yield Refusal(
            Reason.SOURCE_INCOMPLETE,
            f"Source stage has {outstanding} matches outstanding.",
            outstanding,
        )
    if message := no_results_message(source, target):
        yield Refusal(Reason.SOURCE_NO_RESULTS, message)


def source_played_matches(source):
    """The source's matches that can rank anyone: not byes, and not Swiss rounds planned ahead
    and never paired (advancing drops those)."""
    return Match.objects.filter(stage=source, is_bye=False).exclude(
        stage_round__isnull=False, stage_round__paired_at__isnull=True
    )


def no_results_message(source, target=None) -> str:
    """Host-facing sentence for a source nothing was played in (it would seed in start-number
    order), else empty."""
    if source_played_matches(source).exists():
        return ""
    where = f"the {target.name} stage" if target is not None else "this stage"
    return (
        f"{source.name} has no results yet, so there is no ranking to advance from. "
        f"Play it first, or add the teams to {where} by hand."
    )


# --- seeding --------------------------------------------------------------------------------


def _resolve_selection(target, rows, selected_team_ids):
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
        if len(ids) > config.se_bracket_size:
            raise AutoSeedError(
                f"{len(ids)} teams are ticked but the knockout takes {config.se_bracket_size}: "
                f"untick {len(ids) - config.se_bracket_size}."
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


def _selection_audit(plan, resolved):
    """What the host picked, against what was pre-ticked, for the audit entries."""
    pre_ticked = {row.team.pk: row.team.name for row in plan.suggested}
    withdrawn = plan.found.withdrawn
    selected = {row.team.pk for row in resolved}
    return {
        "advance_selection": {
            "selected": [row.team.name for row in resolved],
            "selected_ids": [row.team.pk for row in resolved],
            "not_pre_ticked": [row.team.name for row in resolved if row.team.pk not in pre_ticked],
            "unticked_qualifiers": [name for pk, name in pre_ticked.items() if pk not in selected],
            "outside_source": [row.team.name for row in resolved if row.rank is None],
            "withdrawn_picked": [row.team.name for row in resolved if row.team.pk in withdrawn],
        }
    }


def auto_seed_from_source(
    target_stage: Stage,
    *,
    confirm_cut: ConfirmedCutSnapshot | None = None,
    actor=None,
    selected_team_ids=None,
    keep_seed_order=None,
    discard_planned_rounds=True,
) -> list[StageEntry]:
    """Replace ``target_stage``'s entries with the source's top-N by standings; return them.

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
        # committed after the view's check refuses.
        try:
            lock_tournament(target_stage.league.tournament_id)
        except TournamentArchived as exc:
            raise AutoSeedError(str(exc)) from exc
        target = Stage.objects.select_for_update().get(pk=target_stage.pk)
        config = getattr(target, "soccer_config", None)
        source = config and config.seed_source_stage
        if source is not None:
            # Target is locked first everywhere, so target-then-source ordering cannot deadlock.
            source = Stage.objects.select_for_update().get(pk=source.pk)
            _lock_standings(source)
        if refusal := gate(target, source):
            raise AutoSeedError(refusal.message)
        if discard_planned_rounds:
            discard_unpaired_rounds(source)
        plan = selection_plan(target, source)
        if selected_team_ids is None:
            if plan.snapshot is not None and confirm_cut != plan.snapshot:
                raise AutoSeedTieAtCut(plan)
            selected_team_ids = plan.suggested_ids
        resolved = _resolve_selection(target, plan.rows, selected_team_ids)
        if keep_seed_order:
            resolved = _slot_in(resolved, keep_seed_order)
        with audit_context(additional_data=_selection_audit(plan, resolved)):
            entries = _replace_target_entries(target, [row.team for row in resolved])
            config.auto_seeded_at = timezone.now()
            config.save(update_fields=["auto_seeded_at"])
    logger.info(
        "Auto-seed (host selection): target=%s source=%s selected=%d actor=%s",
        target.pk,
        source.pk,
        len(entries),
        getattr(actor, "username", None),
    )
    return entries


def _slot_in(resolved, kept_team_ids):
    """``resolved`` (in rank order) with the teams of ``kept_team_ids`` in that order: each other
    team goes in at the place its source rank gives it, as far as the list reaches."""
    by_team = {row.team.pk: row for row in resolved}
    slotted = [by_team[t] for t in kept_team_ids if t in by_team]
    kept = {row.team.pk for row in slotted}
    for position, row in enumerate(resolved):
        if row.team.pk not in kept:
            slotted.insert(min(position, len(slotted)), row)
    return slotted


def _lock_standings(source):
    """Lock the rows the standings are computed from: entries, matches and (pk-ordered) teams."""
    team_ids = [entry.team_id for entry in source.entries.select_for_update()]
    list(Match.objects.select_for_update().filter(stage=source))
    list(Team.objects.select_for_update().filter(pk__in=team_ids).order_by("pk"))


def _replace_target_entries(target, teams):
    """Wholesale delete + ``bulk_create`` (logged per row), dealt into groups for a group phase."""
    info = wizard.series_meta(target.league.tournament).get(str(target.pk), {})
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
    log_created(entries)
    return entries
