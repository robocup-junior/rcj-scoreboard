"""Standings: points, then the league's tiebreak order (goal difference, goals scored,
head-to-head, which is recursive, and Buchholz), then a forced order that only decides where
an order is needed."""

from collections import Counter
from dataclasses import dataclass
from itertools import groupby
from operator import attrgetter

from core.models import Stage, StageEntry, Team
from soccer.models import Match
from soccer.results.buchholz import buchholz
from soccer.results.scoring import counted_goals


@dataclass(slots=True)
class Row:
    """``h2h_*`` are filled for rows that were tied when head-to-head was first applied."""

    team: Team
    played: int = 0
    won: int = 0
    drawn: int = 0
    lost: int = 0
    goals_for: int = 0
    goals_against: int = 0
    goal_diff: int = 0
    points: int = 0
    h2h_points: int = 0
    h2h_goal_diff: int = 0
    #: The opponents' points added up (``results.buchholz``); ``None`` unless the league's
    #: tiebreak order uses it.
    buchholz: int | None = None
    rank: int = 0
    qualifies: bool = False
    resolved_by_fallback: bool = False
    #: A group phase's merged ranking: the flag as it was within the row's own group.
    group_fallback: bool = False
    #: The criterion that put this row above the next one: ``points``, a tiebreak key, or
    #: ``seed`` when only the forced order did (the two share a place, #432).
    separated_by: str = ""
    #: Shared place: equal to the row above's when ``resolved_by_fallback``. ``rank`` stays
    #: the forced total order that the cut and Swiss pairing need.
    place: int = 0
    shared: bool = False
    #: An organizer set ``place`` by hand (place_overrides); ``computed_place`` is what it was.
    overridden: bool = False
    computed_place: int = 0
    override_reason: str = ""
    #: An organizer marked the team qualified or not against the cut (place_overrides).
    qual_overridden: bool = False
    qual_computed: bool = False
    qual_reason: str = ""


def compute(stage: Stage, group: int | None = None) -> list[Row]:
    """Rows in rank order (always a total order); withdrawn entries stay in the table."""
    entries = stage.entries.filter(
        status__in={StageEntry.Status.ACTIVE, StageEntry.Status.WITHDRAWN}
    ).select_related("team")
    matches = stage.matches.filter(status__in=Match.REPORTED_STATUSES).select_related(
        "home_team", "away_team"
    )
    if group is not None:
        entries = entries.filter(group=group)
        matches = matches.filter(group=group)

    entries = list(entries)
    rows = {e.team_id: Row(team=e.team) for e in entries}
    matches = list(matches)
    scheme = stage.league.scoring()
    criteria = list(scheme.tiebreak_order)
    _annotate_effective_points(matches, scheme)
    _fold_match_stats(rows, matches)
    if "buchholz" in criteria:
        _set_buchholz(rows, matches, entries, stage, scheme)
    ranked = _rank_partition(list(rows.values()), _index_h2h(matches), criteria)

    num_q = _num_qualifiers(stage)
    for i, row in enumerate(ranked, start=1):
        row.rank = i
        row.qualifies = num_q is not None and i <= num_q
        # The fallback marks a row that was level with the row above on every criterion.
        row.place = ranked[i - 2].place if row.resolved_by_fallback and i > 1 else i
    counts = Counter(row.place for row in ranked)
    for row in ranked:
        row.shared = counts[row.place] > 1
    return ranked


def _annotate_effective_points(matches, scheme):
    """Attach ``_eff_*`` goals/points to each match, tolerating bulk-path nulls.

    Byes default to the canonical bye shape; completed rows with null points derive
    them from goals. Completed games count the league's capped score (``goal_diff_cap``);
    byes and forfeits keep their fixed score. Forfeits with null points (goals cannot say who forfeited) and
    completed rows with null goals are malformed and flagged ``_eff_skip``.
    """
    for m in matches:
        m._eff_skip = False
        if m.is_bye:
            m._eff_home_goals = m.home_goals if m.home_goals is not None else scheme.bye_home_goals
            m._eff_away_goals = 0
            m._eff_home_points = m.home_points if m.home_points is not None else scheme.points_win
            m._eff_away_points = 0
            continue
        m._eff_home_goals = m.home_goals or 0
        m._eff_away_goals = m.away_goals or 0
        if m.status == Match.Status.COMPLETED:
            # The standings count the capped score; the match keeps the actual one (#433).
            m._eff_home_goals, m._eff_away_goals = counted_goals(
                m._eff_home_goals, m._eff_away_goals, scheme.goal_diff_cap
            )
        if m.home_points is not None and m.away_points is not None:
            m._eff_home_points, m._eff_away_points = m.home_points, m.away_points
        elif (
            m.status == Match.Status.COMPLETED
            and m.home_goals is not None
            and m.away_goals is not None
        ):
            m._eff_home_points, m._eff_away_points = Match.auto_points_for(
                m.home_goals, m.away_goals, scheme
            )
        else:
            m._eff_home_points = m._eff_away_points = 0
            m._eff_skip = True


def _fold_match_stats(rows, matches):
    """W/D/L follows goals for completed rows and points for forfeits (points are the SSOT there)."""
    for m in matches:
        if m._eff_skip:
            continue
        if m.is_bye:
            if m.home_team_id in rows:
                _credit(rows[m.home_team_id], m._eff_home_goals, 0, m._eff_home_points, 1)
            continue
        if m.home_team_id is None or m.away_team_id is None:
            continue  # placeholder row; _index_h2h skips it too
        by_points = m.status != Match.Status.COMPLETED
        home = (m._eff_home_goals, m._eff_home_points)
        away = (m._eff_away_goals, m._eff_away_points)
        for team_id, (own_g, own_p), (opp_g, opp_p) in (
            (m.home_team_id, home, away),
            (m.away_team_id, away, home),
        ):
            if team_id not in rows:
                continue
            outcome = _sign(own_p, opp_p)
            if not by_points:
                outcome = _sign(own_g, opp_g) or outcome
            _credit(rows[team_id], own_g, opp_g, own_p, outcome)
    for row in rows.values():
        row.goal_diff = row.goals_for - row.goals_against


def _set_buchholz(rows, matches, entries, stage, scheme):
    """Fill ``Row.buchholz`` from the matches the table counts (one query for the rounds)."""
    rounds = dict(stage.stage_rounds.values_list("pk", "index"))
    games = [
        (
            m.home_team_id,
            None if m.is_bye else m.away_team_id,
            rounds.get(m.stage_round_id),
            not m.is_bye and m.status != Match.Status.COMPLETED,
        )
        for m in matches
        if not m._eff_skip
        and m.home_team_id is not None
        and (m.is_bye or m.away_team_id is not None)
    ]
    totals = buchholz(
        {team_id: row.points for team_id, row in rows.items()},
        games,
        withdrawn={e.team_id for e in entries if e.status == StageEntry.Status.WITHDRAWN},
        points_draw=scheme.points_draw,
    )
    for team_id, row in rows.items():
        row.buchholz = totals[team_id]


def _credit(row, goals_for, goals_against, points, outcome):
    row.played += 1
    row.goals_for += goals_for
    row.goals_against += goals_against
    row.points += points
    if outcome > 0:
        row.won += 1
    elif outcome < 0:
        row.lost += 1
    else:
        row.drawn += 1


def _sign(a, b):
    return (a > b) - (a < b)


def _index_h2h(matches):
    """Non-bye matches by ``frozenset({home_id, away_id})``."""
    idx: dict[frozenset, list[Match]] = {}
    for m in matches:
        if m.is_bye or m._eff_skip or m.home_team_id is None or m.away_team_id is None:
            continue
        idx.setdefault(frozenset({m.home_team_id, m.away_team_id}), []).append(m)
    return idx


def _rank_partition(subset, matches_by_pair, criteria):
    """Order by points, then split each level group by ``criteria`` in the league's order."""
    if len(subset) <= 1:
        return list(subset)
    result: list[Row] = []
    by_points = sorted(subset, key=lambda r: -r.points)
    groups = _group_consecutive(by_points, key=lambda r: r.points)
    for i, g in enumerate(groups):
        if i:
            result[-1].separated_by = "points"
        result.extend(g if len(g) == 1 else _resolve(g, matches_by_pair, criteria, set()))
    return result


def _resolve(tied, matches_by_pair, criteria, written):
    """Order a group level on everything so far by the remaining ``criteria``.

    A criterion that splits the group hands each part on with the same list (head-to-head
    restarts among the smaller group, as the rules say); one that does not split it moves to
    the next criterion. Out of criteria, the forced order decides and marks the rows as such.
    ``written`` holds the rows whose ``h2h_*`` are already set: the first group a row is
    tied in decides what it shows, so every exposed value covers the same subset.
    """
    if not criteria:
        return _apply_fallback(tied)
    criterion, rest = criteria[0], criteria[1:]
    if criterion == "head_to_head":
        parts = _h2h_parts(tied, matches_by_pair, written)
        if parts is None:  # no games among them: nothing to compare
            return _resolve(tied, matches_by_pair, rest, written)
    else:
        parts = _stat_parts(tied, criterion)
    if len(parts) == 1:
        return _resolve(tied, matches_by_pair, rest, written)
    result: list[Row] = []
    for i, part in enumerate(parts):
        if i:
            result[-1].separated_by = criterion
        if len(part) == 1:
            result.extend(part)
        else:
            again = criteria if criterion == "head_to_head" else rest
            result.extend(_resolve(part, matches_by_pair, again, written))
    return result


_STAT = {
    "goal_difference": attrgetter("goal_diff"),
    "goals_scored": attrgetter("goals_for"),
    "buchholz": attrgetter("buchholz"),
}


def _stat_parts(tied, criterion):
    key = _STAT[criterion]
    return _group_consecutive(sorted(tied, key=lambda r: -key(r)), key=key)


def _h2h_parts(tied, matches_by_pair, written):
    """The head-to-head groups of ``tied`` (best first), or ``None`` without a game among them."""
    tied_ids = {r.team.id for r in tied}
    if not any(key.issubset(tied_ids) for key in matches_by_pair):
        return None
    h2h_points = dict.fromkeys(tied_ids, 0)
    h2h_gd = dict.fromkeys(tied_ids, 0)
    for r in tied:
        tid = r.team.id
        for opp_id in tied_ids - {tid}:
            for m in matches_by_pair.get(frozenset({tid, opp_id}), ()):
                home = m.home_team_id == tid
                h2h_points[tid] += m._eff_home_points if home else m._eff_away_points
                gd = m._eff_home_goals - m._eff_away_goals
                h2h_gd[tid] += gd if home else -gd
    for r in tied:
        if r.team.id not in written:
            written.add(r.team.id)
            r.h2h_points = h2h_points[r.team.id]
            r.h2h_goal_diff = h2h_gd[r.team.id]

    def h2h_key(r):
        return (h2h_points[r.team.id], h2h_gd[r.team.id])

    by_h2h = sorted(tied, key=lambda r: tuple(-v for v in h2h_key(r)))
    return _group_consecutive(by_h2h, key=h2h_key)


def _apply_fallback(tied):
    """Order by (start_number, seed, id); every row but the head is marked as fallback-resolved."""
    ordered = sorted(tied, key=_fallback_key)
    for row in ordered[1:]:
        row.resolved_by_fallback = True
    for row in ordered[:-1]:
        row.separated_by = "seed"
    return ordered


def forced_tiebreak_key(team):
    """Sort key that forces an order on teams the sporting criteria cannot separate.

    The one place that decides the forced order (start number, then team seed, then id), so
    it can become a per-league setting (#432). Used where an order is needed (the cut into
    the next stage, Swiss pairing, listing teams that share a place); a final ranking lets
    such teams share a place instead.
    """
    inf = float("inf")
    return (
        team.start_number if team.start_number is not None else inf,
        team.seed if team.seed is not None else inf,
        team.id,
    )


def _fallback_key(r):
    # Team.seed (tournament-wide), not StageEntry.seed, which is an auto-seed output.
    return forced_tiebreak_key(r.team)


def _group_consecutive(rows, key):
    return [list(group) for _, group in groupby(rows, key=key)]


def _num_qualifiers(stage):
    """The cut line on this stage's standings, from what the stages it feeds take."""
    from soccer.stages.intake import cut_for

    return cut_for(stage)
