"""Standings computation (#21).

Pure Python; reads StageEntry (SSOT) and scored Match rows and returns
a totally-ordered list of Row objects per spec §8.

No views. No caching. HTML (#30) and API (#34) callers live elsewhere.
"""

from dataclasses import dataclass

from core.models import Stage, StageEntry, Team
from soccer.models import Match, SoccerStageConfig


@dataclass(slots=True)
class Row:
    """One team's row in the standings table.

    Numeric fields are folded in the main pass; ``h2h_points`` /
    ``h2h_goal_diff`` are populated only when the row was involved in
    a (Points, GD) tie. ``rank``, ``qualifies``, and
    ``resolved_by_fallback`` are set after sorting.
    """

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


_STAT_STATUSES = frozenset(
    {
        Match.Status.COMPLETED,
        Match.Status.FORFEITED,
        Match.Status.WITHDRAWN_FORFEIT,
    }
)


def compute(stage: Stage, group: int | None = None) -> list[Row]:
    """Compute standings for ``stage`` (optionally filtered to ``group``).

    Returns rows ordered by rank ascending. Always yields a total order;
    ties on all sporting criteria are broken by the deterministic
    fallback (``start_number`` ASC, ``seed`` ASC, ``id`` ASC), and
    those rows (except the top of each tied subgroup) are marked
    ``resolved_by_fallback=True``.

    ``group=None`` means "no group filter". For multi-group round-robin
    stages the caller iterates groups and calls this once per group.
    """
    entries_qs = stage.entries.filter(
        status__in={StageEntry.Status.ACTIVE, StageEntry.Status.WITHDRAWN}
    ).select_related("team")
    if group is not None:
        entries_qs = entries_qs.filter(group=group)

    rows: dict[int, Row] = {e.team_id: Row(team=e.team) for e in entries_qs}

    matches_qs = stage.matches.filter(status__in=_STAT_STATUSES).select_related(
        "home_team", "away_team"
    )
    if group is not None:
        matches_qs = matches_qs.filter(group=group)
    matches = list(matches_qs)
    scheme = stage.league.scoring()
    _annotate_effective_points(matches, scheme)

    _fold_match_stats(rows, matches)

    all_rows = list(rows.values())
    matches_by_pair = _index_h2h(matches)
    ranked = _rank_partition(all_rows, matches_by_pair)

    num_q = _num_qualifiers(stage)
    for i, row in enumerate(ranked, start=1):
        row.rank = i
        row.qualifies = num_q is not None and i <= num_q
    return ranked


def _annotate_effective_points(matches: list[Match], scheme) -> None:
    """Attach ``_eff_home_points``, ``_eff_away_points``, ``_eff_home_goals``,
    ``_eff_away_goals`` to each match instance so downstream folders
    never hit ``None`` arithmetic.

    Normally this is a straight read of the persisted columns — they're
    canonicalised by ``Match.save()``. When a bulk path (``QuerySet
    .update``, raw SQL) bypasses ``save()`` and leaves points or goals
    null on a scored row, we derive them:

    - Byes: goals default to ``(bye_home_goals, 0)``, points to
      ``(points_win, 0)`` — the canonical bye shape from the league's
      ``scoring()`` scheme and ``_record_bye_errors``.
    - Non-byes with persisted points: use them as-is (explicit host
      overrides survive).
    - Non-byes with null points, ``COMPLETED`` status, persisted goals:
      derive via goal comparison + ``scheme.points_{win,draw,loss}``
      — same formula as ``Match._auto_points``.
    - Non-byes with null points, FORFEITED or WITHDRAWN_FORFEIT status:
      malformed. Mark ``_eff_skip=True`` and skip in both fold and
      H2H — goals do not indicate who forfeited (the points column
      is the sporting SSOT), so any derived result would fabricate
      the wrong winner.
    - Non-byes with null points AND either goal column null: also
      malformed. ``_eff_skip=True``; skip entirely rather than raise
      from deep inside the fold loop.

    Mutating transient model instances is safe — these objects are
    loaded by ``compute``'s queryset and discarded when the function
    returns; no ``.save()`` call can persist the scratch attributes.
    (Parent spec §8 says ``compute`` does not mutate ``Match``; that
    refers to persisted state, not to scratch attributes on
    instances already headed for garbage collection.)
    """
    pw = scheme.points_win
    pl = scheme.points_loss
    pd = scheme.points_draw
    for m in matches:
        m._eff_skip = False

        if m.is_bye:
            m._eff_home_goals = m.home_goals if m.home_goals is not None else scheme.bye_home_goals
            m._eff_away_goals = 0
            m._eff_home_points = m.home_points if m.home_points is not None else pw
            m._eff_away_points = 0
            continue

        m._eff_home_goals = m.home_goals if m.home_goals is not None else 0
        m._eff_away_goals = m.away_goals if m.away_goals is not None else 0

        if m.home_points is not None and m.away_points is not None:
            m._eff_home_points = m.home_points
            m._eff_away_points = m.away_points
            continue

        # Null points on a scored row only makes sense to auto-derive
        # for regular completed matches — goal comparison then matches
        # ``Match._auto_points``. Forfeit shapes cannot be derived from
        # goals: WITHDRAWN_FORFEIT is pinned to 0:0 goals (which would
        # collapse to a draw derivation) but carries (points_win, 0);
        # FORFEITED may carry partial-match goals (e.g. 3:1) that do
        # not indicate who forfeited. Treat null points on those
        # statuses as malformed data and skip the row entirely —
        # ``_eff_skip=True`` propagates to both fold and H2H so a
        # corrupt row doesn't ghost-bump played/drawn/etc.
        if m.status != Match.Status.COMPLETED:
            m._eff_home_points = 0
            m._eff_away_points = 0
            m._eff_skip = True
            continue

        if m.home_goals is None or m.away_goals is None:
            # COMPLETED with null points AND at least one null goal
            # column is malformed — can't derive a winner, can't
            # auto-compute points. Same handling as the forfeit
            # branch above: skip the row in both fold and H2H.
            m._eff_home_points = 0
            m._eff_away_points = 0
            m._eff_skip = True
        elif m.home_goals > m.away_goals:
            m._eff_home_points = pw
            m._eff_away_points = pl
        elif m.home_goals < m.away_goals:
            m._eff_home_points = pl
            m._eff_away_points = pw
        else:
            m._eff_home_points = pd
            m._eff_away_points = pd


def _fold_match_stats(rows: dict[int, Row], matches: list[Match]) -> None:
    """Mutate rows in place with match-level stats (played, W/D/L,
    goals, points). Byes contribute to the home side only.

    W/D/L is driven by STATUS:

    - ``COMPLETED``: goals first, points as tiebreak. This handles the
      normal happy path (1:0, 2:1, 3:3, 0:0 true draws) uniformly with
      host technical overrides (3:0 → ``(points_win, 0)``), and keeps
      W/D/L meaningful even under degenerate points schemes (e.g.
      ``points_win=0``) where a points-only classifier would collapse
      real wins into draws.
    - ``FORFEITED`` / ``WITHDRAWN_FORFEIT``: points only. Spec §5.2
      makes the points column the source of truth for forfeit
      outcomes; goals can disagree (partial-play FORFEITED 3:1 with
      points ``(0, points_win)`` means the home side was ahead when
      play stopped but the away side wins the fixture). Classifying
      W/L by goals would fabricate the wrong winner.

    Scored non-bye rows whose ``home_team`` or ``away_team`` is NULL
    (placeholder rows pre-bracket/Swiss fill) are skipped entirely —
    ``_index_h2h`` already excludes them, and contributing only the
    non-null side would desync fold and H2H.

    Reads the ``_eff_*`` attributes set by ``_annotate_effective_points``
    so null-column edge cases (bulk updates bypassing ``Match.save()``)
    never raise from arithmetic.
    """
    for m in matches:
        # Malformed scored rows (see _annotate_effective_points) —
        # skip to stay consistent with _index_h2h's exclusion.
        if m._eff_skip:
            continue

        if m.is_bye:
            row = rows.get(m.home_team_id)
            if row is None:
                continue
            row.played += 1
            row.won += 1
            row.goals_for += m._eff_home_goals
            row.points += m._eff_home_points
            continue

        # Placeholder/orphan row: skip to stay consistent with
        # _index_h2h, which also excludes these.
        if m.home_team_id is None or m.away_team_id is None:
            continue

        use_points_for_wdl = m.status != Match.Status.COMPLETED
        home = rows.get(m.home_team_id)
        away = rows.get(m.away_team_id)
        for row, own_g, opp_g, own_p, opp_p in (
            (home, m._eff_home_goals, m._eff_away_goals, m._eff_home_points, m._eff_away_points),
            (away, m._eff_away_goals, m._eff_home_goals, m._eff_away_points, m._eff_home_points),
        ):
            if row is None:
                continue
            row.played += 1
            row.goals_for += own_g
            row.goals_against += opp_g
            row.points += own_p
            _bump_wdl(row, own_g, opp_g, own_p, opp_p, use_points_for_wdl)
    for row in rows.values():
        row.goal_diff = row.goals_for - row.goals_against


def _bump_wdl(
    row: Row,
    own_g: int,
    opp_g: int,
    own_p: int,
    opp_p: int,
    use_points_for_wdl: bool,
) -> None:
    """Increment exactly one of ``won`` / ``drawn`` / ``lost``.

    ``use_points_for_wdl`` picks the classifier. Forfeit statuses pass
    True because points are the SSOT there; COMPLETED passes False so
    goals drive the classification (with points as tiebreak on 0:0
    and other goal-ties)."""
    if use_points_for_wdl:
        if own_p > opp_p:
            row.won += 1
        elif own_p < opp_p:
            row.lost += 1
        else:
            row.drawn += 1
        return

    if own_g > opp_g:
        row.won += 1
    elif own_g < opp_g:
        row.lost += 1
    elif own_p > opp_p:
        row.won += 1
    elif own_p < opp_p:
        row.lost += 1
    else:
        row.drawn += 1


def _index_h2h(matches: list[Match]) -> dict[frozenset, list[Match]]:
    """Index non-bye matches by ``frozenset({home_id, away_id})``.

    Byes never create a pair entry (their ``away_team_id`` is None), so
    H2H computations naturally exclude them per spec §8.3.
    """
    idx: dict[frozenset, list[Match]] = {}
    for m in matches:
        if m.is_bye or m._eff_skip or m.home_team_id is None or m.away_team_id is None:
            continue
        key = frozenset({m.home_team_id, m.away_team_id})
        idx.setdefault(key, []).append(m)
    return idx


def _rank_partition(subset: list[Row], matches_by_pair) -> list[Row]:
    """Sort ``subset`` per the full tiebreaker chain: Points → GD →
    H2H (recursive inside the tied subset) → deterministic fallback."""
    if len(subset) <= 1:
        return list(subset)

    by_pg = sorted(subset, key=lambda r: (-r.points, -r.goal_diff))
    result: list[Row] = []
    for g in _group_consecutive(by_pg, key=lambda r: (r.points, r.goal_diff)):
        if len(g) == 1:
            result.extend(g)
            continue
        result.extend(_resolve_h2h(g, matches_by_pair))
    return result


def _resolve_h2h(
    tied: list[Row],
    matches_by_pair,
    *,
    write_row_stats: bool = True,
) -> list[Row]:
    """Resolve a (Points, GD)-tied subset via recursive H2H + fallback.

    Issue #21 acceptance: "H2H recursion inside the tied subset;
    recursion terminates via the fallback." Each pass recomputes H2H
    against the CURRENT subset's own matches (so stats against teams
    no longer in the subset stop counting), splits into subgroups by
    ``(h2h_points, h2h_goal_diff)``, and recurses into each still-tied
    subgroup. When a recursion step makes no progress (the subgroup
    didn't shrink), that means the subset ties on H2H too and we fall
    through to the deterministic fallback. The ``tied_ids`` guard
    below also structurally excludes byes — byes never create a
    ``matches_by_pair`` entry because ``away_team_id`` is None on a
    bye row, so they can't appear in the pair index regardless.

    ``write_row_stats`` controls whether the computed H2H stats are
    reflected on ``Row.h2h_points`` / ``Row.h2h_goal_diff`` for the
    UI/API tooltip contract. Only the TOP-level call (from
    ``_rank_partition``) writes; recursive calls compute locally so
    that rows resolved at different recursion depths don't end up
    with incomparable H2H stats on the final Row (codex round 2
    IMPORTANT #3).
    """
    # Short-circuit: if none of the tied pairs have a direct fixture,
    # H2H cannot distinguish them — skip straight to fallback. This
    # avoids O(n²) pair iteration on large all-zero stages (e.g. a
    # brand-new stage with every entry still on 0 played).
    tied_ids = {r.team.id for r in tied}
    if not _any_pair_has_match(tied_ids, matches_by_pair):
        return _apply_fallback(tied)

    # Compute H2H stats into a local dict rather than mutating Row;
    # Row.h2h_* is written at the end only when ``write_row_stats``
    # is True (top-level call).
    h2h_points: dict[int, int] = dict.fromkeys(tied_ids, 0)
    h2h_goal_diff: dict[int, int] = dict.fromkeys(tied_ids, 0)
    for r in tied:
        for opp_id in tied_ids:
            if opp_id == r.team.id:
                continue
            for m in matches_by_pair.get(frozenset({r.team.id, opp_id}), ()):
                if m.home_team_id == r.team.id:
                    own_g, opp_g, own_p = (
                        m._eff_home_goals,
                        m._eff_away_goals,
                        m._eff_home_points,
                    )
                else:
                    own_g, opp_g, own_p = (
                        m._eff_away_goals,
                        m._eff_home_goals,
                        m._eff_away_points,
                    )
                h2h_points[r.team.id] += own_p
                h2h_goal_diff[r.team.id] += own_g - opp_g

    if write_row_stats:
        for r in tied:
            r.h2h_points = h2h_points[r.team.id]
            r.h2h_goal_diff = h2h_goal_diff[r.team.id]

    by_h = sorted(
        tied,
        key=lambda r: (-h2h_points[r.team.id], -h2h_goal_diff[r.team.id]),
    )
    result: list[Row] = []
    for sg in _group_consecutive(
        by_h,
        key=lambda r: (h2h_points[r.team.id], h2h_goal_diff[r.team.id]),
    ):
        if len(sg) == 1:
            result.extend(sg)
            continue
        # Recurse on the still-tied subgroup if it's strictly smaller
        # than the input; otherwise H2H made no progress and the only
        # remaining rung is the deterministic fallback. Recursive
        # calls don't overwrite Row.h2h_* — the exposed fields stay
        # pinned to the TOP-level tied-subset computation.
        if len(sg) < len(tied):
            result.extend(_resolve_h2h(sg, matches_by_pair, write_row_stats=False))
        else:
            result.extend(_apply_fallback(sg))
    return result


def _apply_fallback(tied: list[Row]) -> list[Row]:
    """Order ``tied`` by the deterministic fallback and mark every row
    except the head as ``resolved_by_fallback=True``. Parent spec §8.1
    anchors the marking on ``i > 0`` so the "winner" of the fallback
    is not flagged."""
    ordered = sorted(tied, key=_fallback_key)
    for row in ordered[1:]:
        row.resolved_by_fallback = True
    return ordered


def _any_pair_has_match(tied_ids: set[int], matches_by_pair) -> bool:
    """True iff at least one pair drawn from ``tied_ids`` appears in
    ``matches_by_pair``. Iterates the (typically sparse) index rather
    than enumerating O(n²) pairs across the tied set."""
    return any(key.issubset(tied_ids) for key in matches_by_pair)


def _fallback_key(r: Row):
    """Deterministic-fallback sort key: ``Team.start_number`` ASC,
    ``Team.seed`` ASC, ``Team.id`` ASC — per parent spec §8.1's
    pseudocode. NULL values sort last via ``float('inf')`` sentinels;
    a plain ``None`` in the tuple would raise under Python's typed
    comparison rules.

    Note on the seed field choice: the fallback reads the TEAM-level
    ``Team.seed`` (tournament-wide), NOT the stage-local
    ``StageEntry.seed``. The stage-local seed is an OUTPUT of
    auto-seeding (#25) that reflects the prior stage's standings;
    using it here would circularly feed standings back into itself.
    Hosts pre-empting a tie adjust ``Team.start_number`` — the first
    column of this key — which is the parent spec's documented
    override path."""
    t = r.team
    sn = t.start_number if t.start_number is not None else float("inf")
    sd = t.seed if t.seed is not None else float("inf")
    return (sn, sd, t.id)


def _group_consecutive(rows, key):
    """Yield consecutive runs of ``rows`` that share ``key(row)``.

    Equivalent to ``itertools.groupby`` materialised as lists; spelt
    out to make the tiebreaker flow readable end-to-end.
    """
    group: list[Row] = []
    current_key = object()  # sentinel distinct from any real key
    for row in rows:
        k = key(row)
        if k != current_key:
            if group:
                yield group
            group = [row]
            current_key = k
        else:
            group.append(row)
    if group:
        yield group


def _num_qualifiers(stage) -> int | None:
    """Return ``num_qualifiers`` from the stage's SoccerStageConfig, or
    None if no config exists. A missing config is not an error here —
    ``compute`` is called on freshly-built stages in tests and by
    callers that simply don't care about qualification status."""
    try:
        return stage.soccer_config.num_qualifiers
    except SoccerStageConfig.DoesNotExist:
        return None
