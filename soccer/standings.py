"""Standings: points -> goal difference -> head-to-head (recursive) -> deterministic fallback."""

from dataclasses import dataclass
from itertools import groupby

from core.models import Stage, StageEntry, Team
from soccer.models import Match, SoccerStageConfig
from soccer.scoring import counted_goals


@dataclass(slots=True)
class Row:
    """``h2h_*`` are filled only for rows that were tied on (points, GD) at the top level."""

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
    rank: int = 0
    qualifies: bool = False
    resolved_by_fallback: bool = False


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

    rows = {e.team_id: Row(team=e.team) for e in entries}
    matches = list(matches)
    _annotate_effective_points(matches, stage.league.scoring())
    _fold_match_stats(rows, matches)
    ranked = _rank_partition(list(rows.values()), _index_h2h(matches))

    num_q = _num_qualifiers(stage)
    for i, row in enumerate(ranked, start=1):
        row.rank = i
        row.qualifies = num_q is not None and i <= num_q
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


def _rank_partition(subset, matches_by_pair):
    if len(subset) <= 1:
        return list(subset)
    result: list[Row] = []
    by_pg = sorted(subset, key=lambda r: (-r.points, -r.goal_diff))
    for g in _group_consecutive(by_pg, key=lambda r: (r.points, r.goal_diff)):
        result.extend(g if len(g) == 1 else _resolve_h2h(g, matches_by_pair))
    return result


def _resolve_h2h(tied, matches_by_pair, *, write_row_stats=True):
    """Order a (points, GD)-tied subset by H2H among themselves, recursing on sub-ties.

    Only the top-level call writes ``Row.h2h_*`` so every exposed value is computed over
    the same subset. A subgroup that does not shrink falls through to the fallback.
    """
    tied_ids = {r.team.id for r in tied}
    if not any(key.issubset(tied_ids) for key in matches_by_pair):
        return _apply_fallback(tied)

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
    if write_row_stats:
        for r in tied:
            r.h2h_points = h2h_points[r.team.id]
            r.h2h_goal_diff = h2h_gd[r.team.id]

    def h2h_key(r):
        return (h2h_points[r.team.id], h2h_gd[r.team.id])

    result: list[Row] = []
    by_h2h = sorted(tied, key=lambda r: tuple(-v for v in h2h_key(r)))
    for sg in _group_consecutive(by_h2h, key=h2h_key):
        if len(sg) == 1:
            result.extend(sg)
        elif len(sg) < len(tied):
            result.extend(_resolve_h2h(sg, matches_by_pair, write_row_stats=False))
        else:
            result.extend(_apply_fallback(sg))
    return result


def _apply_fallback(tied):
    """Order by (start_number, seed, id); every row but the head is marked as fallback-resolved."""
    ordered = sorted(tied, key=_fallback_key)
    for row in ordered[1:]:
        row.resolved_by_fallback = True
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
    try:
        return stage.soccer_config.num_qualifiers
    except SoccerStageConfig.DoesNotExist:
        return None
