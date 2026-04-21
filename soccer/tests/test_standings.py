"""Tests for soccer.standings.compute (#21)."""

import pytest
from django.utils import timezone

from core.models import StageEntry
from core.tests.factories import StageEntryFactory, StageFactory, TeamFactory, UserFactory
from soccer.models import Match
from soccer.standings import Row, compute
from soccer.tests.factories import MatchFactory


def test_row_defaults():
    """Row() is constructible with only a team; all numeric fields
    default to 0 and flag fields default to False/0."""
    sentinel_team = object()
    r = Row(team=sentinel_team)
    assert r.team is sentinel_team
    assert r.played == 0
    assert r.won == 0
    assert r.drawn == 0
    assert r.lost == 0
    assert r.goals_for == 0
    assert r.goals_against == 0
    assert r.goal_diff == 0
    assert r.points == 0
    assert r.h2h_points == 0
    assert r.h2h_goal_diff == 0
    assert r.rank == 0
    assert r.qualifies is False
    assert r.resolved_by_fallback is False


def test_row_has_slots():
    """Row uses slots=True to catch attribute typos at dev time."""
    r = Row(team=object())
    with pytest.raises(AttributeError):
        r.nonexistent_attr = 42


@pytest.mark.django_db
def test_compute_empty_stage_returns_empty_list():
    """A stage with zero entries returns an empty list."""
    stage = StageFactory()
    assert compute(stage) == []


@pytest.mark.django_db
def test_compute_single_entry_zero_matches():
    """A stage with one entry and no matches returns a single row,
    rank=1, played=0."""
    stage = StageFactory()
    team = TeamFactory(league=stage.league)
    StageEntryFactory(stage=stage, team=team)
    rows = compute(stage)
    assert len(rows) == 1
    assert rows[0].team == team
    assert rows[0].rank == 1
    assert rows[0].played == 0
    assert rows[0].points == 0
    assert rows[0].qualifies is False  # no soccer_config -> no qualifiers


def _complete(match, home_goals, away_goals, *, reporter=None):
    """Transition a scheduled match to completed with the given score.

    MatchFactory produces a scheduled row; completed matches require
    reported_by + reported_at + goals (enforced in Match._validate).
    Auto-points kicks in because both home_points / away_points are
    null — this matches the normal result-entry path.
    """
    if reporter is None:
        reporter = UserFactory()
    match.status = Match.Status.COMPLETED
    match.home_goals = home_goals
    match.away_goals = away_goals
    match.reported_by = reporter
    match.reported_at = timezone.now()
    match.save()
    match.refresh_from_db()
    return match


@pytest.mark.django_db
def test_points_only_ranking():
    """Two teams, team A wins the only match; A ranks 1, B ranks 2."""
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")
    StageEntryFactory(stage=stage, team=a)
    StageEntryFactory(stage=stage, team=b)
    _complete(MatchFactory(stage=stage, home_team=a, away_team=b), 3, 1)

    rows = compute(stage)
    assert [r.team for r in rows] == [a, b]
    assert rows[0].rank == 1
    assert rows[0].won == 1 and rows[0].drawn == 0 and rows[0].lost == 0
    assert rows[0].points == stage.league.tournament.points_win
    assert rows[0].goals_for == 3 and rows[0].goals_against == 1
    assert rows[0].goal_diff == 2
    assert rows[1].rank == 2
    assert rows[1].points == stage.league.tournament.points_loss
    assert rows[1].goal_diff == -2
    for r in rows:
        assert r.resolved_by_fallback is False


@pytest.mark.django_db
def test_gd_tiebreak_when_points_equal():
    """Three teams each 1W-1L; GD breaks: A (+2) > C (0) > B (-2)."""
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")
    c = TeamFactory(league=stage.league, name="C")
    for t in (a, b, c):
        StageEntryFactory(stage=stage, team=t)

    # A beats B 5:1, B beats C 3:1, C beats A 2:0 -> all 3 have 1W/1L.
    # Goal diffs: A = (5-1) + (0-2) = +2
    #             B = (1-5) + (3-1) = -2
    #             C = (1-3) + (2-0) =  0
    _complete(MatchFactory(stage=stage, home_team=a, away_team=b), 5, 1)
    _complete(MatchFactory(stage=stage, home_team=b, away_team=c), 3, 1)
    _complete(MatchFactory(stage=stage, home_team=c, away_team=a), 2, 0)

    rows = compute(stage)
    # Ranked by GD: A(+2), C(0), B(-2).
    assert [r.team for r in rows] == [a, c, b]
    assert [r.goal_diff for r in rows] == [2, 0, -2]
    for r in rows:
        assert r.resolved_by_fallback is False


@pytest.mark.django_db
def test_h2h_points_breaks_tie():
    """Four teams. A and B finish with equal points and equal GD; A
    beat B head-to-head 1:0, so the H2H-points rung ranks A above B
    without touching the deterministic fallback.

    The H2H-points rung can't fire in a 3-team, 3-match round-robin --
    any such tie on (points, GD) necessarily also ties on H2H points
    (the tied subset IS the whole stage, and every team's H2H record
    matches their overall record by definition). The smallest stage
    where it fires in isolation is 4 teams with distinct results
    against a non-tied bystander.
    """
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")
    c = TeamFactory(league=stage.league, name="C")
    d = TeamFactory(league=stage.league, name="D")
    for t in (a, b, c, d):
        StageEntryFactory(stage=stage, team=t)

    # A: beats B 1:0, beats C 3:0, loses D 0:2
    #   -> 2W-1L, GF=4, GA=2, GD=+2
    # B: loses A 0:1, beats C 2:0, beats D 1:0
    #   -> 2W-1L, GF=3, GA=1, GD=+2
    # A and B tied on (points, GD). H2H: A beat B 1:0 -> A > B by H2H pts.
    _complete(MatchFactory(stage=stage, home_team=a, away_team=b), 1, 0)
    _complete(MatchFactory(stage=stage, home_team=a, away_team=c), 3, 0)
    _complete(MatchFactory(stage=stage, home_team=d, away_team=a), 2, 0)
    _complete(MatchFactory(stage=stage, home_team=b, away_team=c), 2, 0)
    _complete(MatchFactory(stage=stage, home_team=b, away_team=d), 1, 0)
    _complete(MatchFactory(stage=stage, home_team=c, away_team=d), 2, 1)

    rows = compute(stage)
    top_two = rows[:2]
    assert [r.team for r in top_two] == [a, b]
    assert top_two[0].points == top_two[1].points
    assert top_two[0].goal_diff == top_two[1].goal_diff
    assert top_two[0].h2h_points > top_two[1].h2h_points
    assert top_two[0].resolved_by_fallback is False
    assert top_two[1].resolved_by_fallback is False


@pytest.mark.django_db
def test_h2h_goal_diff_breaks_tie_when_h2h_points_equal():
    """Three teams tied on (points, GD); within the tied subset, H2H
    points draws two of them level but H2H goal difference splits them.

    Construction: four teams, where A, B, C all end on the same
    (points, GD). In H2H among {A, B, C}: A beats B 2:0, B beats C 2:0,
    C beats A 1:0. H2H points: A=1pw, B=1pw, C=1pw -- tied. H2H GD:
    A=+1, B=0, C=-1 -> A > B > C. No fallback.
    """
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")
    c = TeamFactory(league=stage.league, name="C")
    d = TeamFactory(league=stage.league, name="D")
    for t in (a, b, c, d):
        StageEntryFactory(stage=stage, team=t)

    # Intra-tied-subset cycle with asymmetric GDs.
    _complete(MatchFactory(stage=stage, home_team=a, away_team=b), 2, 0)
    _complete(MatchFactory(stage=stage, home_team=b, away_team=c), 2, 0)
    _complete(MatchFactory(stage=stage, home_team=c, away_team=a), 1, 0)
    # After cycle GDs: A=+1, B=0, C=-1. Beat D by 1, 2, 3 respectively so
    # overall GD is +2 for each.
    _complete(MatchFactory(stage=stage, home_team=a, away_team=d), 1, 0)
    _complete(MatchFactory(stage=stage, home_team=b, away_team=d), 2, 0)
    _complete(MatchFactory(stage=stage, home_team=c, away_team=d), 3, 0)

    rows = compute(stage)
    top_three = rows[:3]
    assert [r.team for r in top_three] == [a, b, c]
    # All three share (points, GD); H2H points equal; H2H GD splits them.
    assert len({r.points for r in top_three}) == 1
    assert len({r.goal_diff for r in top_three}) == 1
    assert len({r.h2h_points for r in top_three}) == 1
    assert [r.h2h_goal_diff for r in top_three] == [1, 0, -1]
    for r in top_three:
        assert r.resolved_by_fallback is False


@pytest.mark.django_db
def test_three_cycle_resolves_via_fallback():
    """Classic 3-team cycle (A>B>C>A, 1:0 each) with distinct
    start_numbers. All three finish on (1W-1L, GD=0, equal points,
    equal H2H points, equal H2H GD). Fallback orders by start_number
    ASC; rows 2 and 3 are marked resolved_by_fallback. Row 1 (the
    fallback "winner") is NOT marked, per spec §8.1."""
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A", start_number=1)
    b = TeamFactory(league=stage.league, name="B", start_number=2)
    c = TeamFactory(league=stage.league, name="C", start_number=3)
    for t in (a, b, c):
        StageEntryFactory(stage=stage, team=t)

    _complete(MatchFactory(stage=stage, home_team=a, away_team=b), 1, 0)
    _complete(MatchFactory(stage=stage, home_team=b, away_team=c), 1, 0)
    _complete(MatchFactory(stage=stage, home_team=c, away_team=a), 1, 0)

    rows = compute(stage)
    assert [r.team for r in rows] == [a, b, c]
    # All three share every sporting criterion.
    assert len({r.points for r in rows}) == 1
    assert len({r.goal_diff for r in rows}) == 1
    assert len({r.h2h_points for r in rows}) == 1
    assert len({r.h2h_goal_diff for r in rows}) == 1
    # Fallback marking: top row unflagged, rows 2 and 3 flagged.
    assert rows[0].resolved_by_fallback is False
    assert rows[1].resolved_by_fallback is True
    assert rows[2].resolved_by_fallback is True


@pytest.mark.django_db
def test_fallback_respects_null_start_number_and_seed():
    """When start_number is NULL, the row sorts AFTER teams with any
    numeric start_number. Same for seed. Id is the ultimate tiebreak."""
    stage = StageFactory()
    # Three teams, all sporting stats will tie. Start numbers:
    # A: 5, B: None, C: None. Seeds: A: None, B: 1, C: None.
    # Expected fallback order: A (start=5) < B (start=None, seed=1) <
    # C (start=None, seed=None -> ordered by id).
    a = TeamFactory(league=stage.league, name="A", start_number=5, seed=None)
    b = TeamFactory(league=stage.league, name="B", start_number=None, seed=1)
    c = TeamFactory(league=stage.league, name="C", start_number=None, seed=None)
    for t in (a, b, c):
        StageEntryFactory(stage=stage, team=t)
    _complete(MatchFactory(stage=stage, home_team=a, away_team=b), 1, 0)
    _complete(MatchFactory(stage=stage, home_team=b, away_team=c), 1, 0)
    _complete(MatchFactory(stage=stage, home_team=c, away_team=a), 1, 0)

    rows = compute(stage)
    assert [r.team for r in rows] == [a, b, c]
    assert rows[0].resolved_by_fallback is False
    assert rows[1].resolved_by_fallback is True
    assert rows[2].resolved_by_fallback is True


@pytest.mark.django_db
def test_bye_contribution():
    """A bye row contributes +1 played, +1 won, +10 GF, +points_win
    points, and 0 GA."""
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")  # bystander
    for t in (a, b):
        StageEntryFactory(stage=stage, team=t)

    # Create a bye row directly -- MatchFactory doesn't default to byes.
    # The Match model canonicalises everything (10:0, points_win:0,
    # status=completed) in _apply_auto_fills.
    Match.objects.create(
        stage=stage,
        sequence=9000,
        home_team=a,
        away_team=None,
        is_bye=True,
    )

    rows = compute(stage)
    row_a = next(r for r in rows if r.team == a)
    assert row_a.played == 1
    assert row_a.won == 1
    assert row_a.drawn == 0
    assert row_a.lost == 0
    assert row_a.goals_for == 10
    assert row_a.goals_against == 0
    assert row_a.goal_diff == 10
    assert row_a.points == stage.league.tournament.points_win


@pytest.mark.django_db
def test_bye_excluded_from_h2h():
    """When two tied teams are separated only by byes, the byes do NOT
    count as H2H (different opponents); they fall to the fallback.

    Setup: A and B each play one real match (a 0:0 draw vs a shared
    opponent C) and each hold one bye. Overall they are tied on
    (points, GD), have no direct fixture between them, so H2H points
    and H2H GD are both 0 -> fallback breaks the tie.
    """
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A", start_number=1)
    b = TeamFactory(league=stage.league, name="B", start_number=2)
    c = TeamFactory(league=stage.league, name="C", start_number=3)  # opponent
    for t in (a, b, c):
        StageEntryFactory(stage=stage, team=t)

    # A draws C 0:0; B draws C 0:0.
    _complete(MatchFactory(stage=stage, home_team=a, away_team=c), 0, 0)
    _complete(MatchFactory(stage=stage, home_team=b, away_team=c), 0, 0)
    # A and B each receive a bye.
    # High sequence numbers avoid colliding with MatchFactory's global
    # factory.Sequence counter across the test module.
    Match.objects.create(stage=stage, sequence=9000, home_team=a, away_team=None, is_bye=True)
    Match.objects.create(stage=stage, sequence=9001, home_team=b, away_team=None, is_bye=True)

    rows = compute(stage)
    # A and B are tied on (points, GD) and have no H2H fixture ->
    # fallback orders by start_number ASC (A=1, B=2).
    a_row = next(r for r in rows if r.team == a)
    b_row = next(r for r in rows if r.team == b)
    assert a_row.rank < b_row.rank
    assert a_row.points == b_row.points
    assert a_row.goal_diff == b_row.goal_diff
    # H2H scores zero on both -- bye excluded, no direct match between
    # A and B.
    assert a_row.h2h_points == 0
    assert b_row.h2h_points == 0
    # Fallback marking: A wins the fallback (not flagged); B loses it.
    assert a_row.resolved_by_fallback is False
    assert b_row.resolved_by_fallback is True


@pytest.mark.django_db
def test_withdrawn_team_stays_in_standings_with_real_stats():
    """A team whose StageEntry.status='withdrawn' still appears in
    standings. Their pre-withdrawal results and any post-withdrawal
    forfeits contribute normally.

    Withdrawal conversion itself (scheduled -> withdrawn_forfeit) is
    out of scope for this module -- we set up the end state directly
    and verify compute() folds both kinds of results.
    """
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")
    for t in (a, b):
        StageEntryFactory(stage=stage, team=t)
    # B withdraws after playing (and losing) one real match.
    b_entry = StageEntry.objects.get(stage=stage, team=b)
    b_entry.status = StageEntry.Status.WITHDRAWN
    b_entry.save()

    _complete(MatchFactory(stage=stage, home_team=a, away_team=b), 3, 0)
    # A later scheduled match converts to a withdrawn_forfeit 0:0 with
    # (points_win, 0) against B, awarded to A. Build it directly to
    # avoid depending on the withdrawal pipeline here.
    reporter = UserFactory()
    t = stage.league.tournament
    Match.objects.create(
        stage=stage,
        sequence=9000,
        home_team=a,
        away_team=b,
        home_goals=0,
        away_goals=0,
        home_points=t.points_win,
        away_points=0,
        status=Match.Status.WITHDRAWN_FORFEIT,
        reported_by=reporter,
        reported_at=timezone.now(),
    )

    rows = compute(stage)
    teams = {r.team: r for r in rows}
    assert set(teams) == {a, b}
    # A: 3:0 real win + withdrawn_forfeit (0:0 goals, points_win:0).
    # W/D/L is driven by POINTS, so both contribute as wins for A — the
    # forfeit's pinned 0:0 goal shape does not collapse into a draw.
    assert teams[a].played == 2
    assert teams[a].won == 2
    assert teams[a].drawn == 0
    assert teams[a].goals_for == 3 and teams[a].goals_against == 0
    assert teams[a].points == 2 * t.points_win
    # B: 0:3 loss + withdrawn_forfeit (0:0 goals, 0:points_win). Both
    # fold as losses via the points-driven W/D/L path. Points: loss +
    # 0 (the forfeit's away side gets the 0 in the (points_win, 0) pair).
    assert teams[b].played == 2
    assert teams[b].lost == 2
    assert teams[b].drawn == 0
    assert teams[b].goals_for == 0 and teams[b].goals_against == 3
    assert teams[b].points == t.points_loss


@pytest.mark.django_db
def test_group_filter_isolates_groups():
    """compute(stage, group=1) ignores group 2 matches and entries."""
    stage = StageFactory()
    # Group 1: A (winner), B (loser). Group 2: C, D.
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")
    c = TeamFactory(league=stage.league, name="C")
    d = TeamFactory(league=stage.league, name="D")
    StageEntryFactory(stage=stage, team=a, group=1)
    StageEntryFactory(stage=stage, team=b, group=1)
    StageEntryFactory(stage=stage, team=c, group=2)
    StageEntryFactory(stage=stage, team=d, group=2)

    _complete(MatchFactory(stage=stage, group=1, home_team=a, away_team=b), 2, 0)
    _complete(MatchFactory(stage=stage, group=2, home_team=c, away_team=d), 5, 0)

    rows_g1 = compute(stage, group=1)
    assert {r.team for r in rows_g1} == {a, b}
    assert rows_g1[0].team == a

    rows_g2 = compute(stage, group=2)
    assert {r.team for r in rows_g2} == {c, d}
    assert rows_g2[0].team == c
    # Crosscheck: group 2's big win doesn't leak into group 1's GD.
    assert next(r for r in rows_g1 if r.team == a).goals_for == 2


@pytest.mark.django_db
def test_forfeit_contributes_to_standings():
    """A forfeited match carries points_win:0 and counts as a real
    win/loss in standings."""
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")
    for team in (a, b):
        StageEntryFactory(stage=stage, team=team)

    reporter = UserFactory()
    t = stage.league.tournament
    m = MatchFactory(stage=stage, home_team=a, away_team=b)
    m.status = Match.Status.FORFEITED
    m.home_goals = 0
    m.away_goals = 0
    m.home_points = t.points_win
    m.away_points = 0
    m.reported_by = reporter
    m.reported_at = timezone.now()
    m.save()

    rows = compute(stage)
    row_a = next(r for r in rows if r.team == a)
    row_b = next(r for r in rows if r.team == b)
    assert row_a.played == 1
    assert row_a.points == t.points_win
    assert row_b.played == 1
    assert row_b.points == 0


@pytest.mark.django_db
def test_cancelled_match_excluded():
    """Cancelled matches carry no score and must not touch standings."""
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")
    for team in (a, b):
        StageEntryFactory(stage=stage, team=team)

    m = MatchFactory(stage=stage, home_team=a, away_team=b)
    m.status = Match.Status.CANCELLED
    m.save()

    rows = compute(stage)
    for r in rows:
        assert r.played == 0
        assert r.points == 0


@pytest.mark.django_db
def test_qualifies_flag_from_soccer_config():
    """qualifies=True for ranks <= soccer_config.num_qualifiers; False
    otherwise. With no config, no row qualifies."""
    from soccer.tests.factories import SoccerStageConfigFactory

    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")
    c = TeamFactory(league=stage.league, name="C")
    for t in (a, b, c):
        StageEntryFactory(stage=stage, team=t)
    _complete(MatchFactory(stage=stage, home_team=a, away_team=b), 2, 0)
    _complete(MatchFactory(stage=stage, home_team=a, away_team=c), 2, 0)
    _complete(MatchFactory(stage=stage, home_team=b, away_team=c), 2, 0)

    # No soccer_config yet -> no qualifiers.
    rows = compute(stage)
    assert [r.qualifies for r in rows] == [False, False, False]

    # With num_qualifiers=2, top two qualify.
    SoccerStageConfigFactory(stage=stage, num_qualifiers=2)
    rows = compute(stage)
    assert [r.qualifies for r in rows] == [True, True, False]


@pytest.mark.django_db
def test_explicit_points_override_respected():
    """Host-supplied explicit (home_points, away_points) win out over
    auto-points from goal comparison. Spec §8.1 apply_match comment."""
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")
    for team in (a, b):
        StageEntryFactory(stage=stage, team=team)

    reporter = UserFactory()
    t = stage.league.tournament
    # Normally 3:0 -> auto points would be (points_win, points_loss).
    # Override to a technical (points_win, 0) -- e.g., host awards a
    # clean 3:0 loss.
    m = MatchFactory(stage=stage, home_team=a, away_team=b)
    m.status = Match.Status.COMPLETED
    m.home_goals = 3
    m.away_goals = 0
    m.home_points = t.points_win
    m.away_points = 0
    m.reported_by = reporter
    m.reported_at = timezone.now()
    m.save()

    rows = compute(stage)
    row_a = next(r for r in rows if r.team == a)
    row_b = next(r for r in rows if r.team == b)
    assert row_a.points == t.points_win
    assert row_b.points == 0
    # With default points_loss=0, the auto path would also yield 0 for
    # B. Flip Tournament.points_loss to a non-zero value to make the
    # override observable.
    t.points_loss = 1
    t.save()
    rows = compute(stage)
    row_b = next(r for r in rows if r.team == b)
    # Override persists: B is still on 0 points, not the new
    # points_loss=1 value, because the match carried explicit
    # home_points/away_points at save time and compute() reads those.
    assert row_b.points == 0


@pytest.mark.django_db
def test_h2h_pair_index_aggregates_both_legs():
    """rr_legs=2: every pair plays twice. When two teams are tied on
    (points, GD), both direct fixtures feed the H2H aggregation. If
    the two legs' scores are symmetric (A wins leg 1 by k goals, B
    wins leg 2 by k goals), overall (points, GD) AND H2H stats are
    all tied — the fallback takes over. If the legs are asymmetric
    (A wins leg 1 by k1, B wins leg 2 by k2, k1 != k2), overall GD
    differs and the tiebreaker never reaches H2H.

    So a two-team rr_legs=2 construction cannot isolate the H2H-GD
    rung with the pair index summing both legs. The pair index
    multi-match plumbing IS exercised in every H2H pass — the lookup
    ``matches_by_pair.get(...)`` returns a list and ``_resolve_h2h``
    iterates it. This test pins the behaviour on the simpler case:
    two symmetric legs yield tied h2h stats and fallback.
    """
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A", start_number=1)
    b = TeamFactory(league=stage.league, name="B", start_number=2)
    for team in (a, b):
        StageEntryFactory(stage=stage, team=team)

    # Symmetric 2:1 legs.
    _complete(MatchFactory(stage=stage, home_team=a, away_team=b), 2, 1)
    _complete(MatchFactory(stage=stage, home_team=b, away_team=a), 2, 1)

    rows = compute(stage)
    row_a = next(r for r in rows if r.team == a)
    row_b = next(r for r in rows if r.team == b)
    # Overall tied: 1W-1L, GF=GA=3, GD=0, points=pw+pl.
    assert row_a.points == row_b.points
    assert row_a.goal_diff == row_b.goal_diff == 0
    # H2H across both legs is also tied (each gets pw+pl, GD=0).
    assert row_a.h2h_points == row_b.h2h_points
    assert row_a.h2h_goal_diff == row_b.h2h_goal_diff == 0
    # Fallback orders A (start_number=1) above B (start_number=2).
    assert row_a.rank == 1 and row_b.rank == 2
    assert row_a.resolved_by_fallback is False
    assert row_b.resolved_by_fallback is True


@pytest.mark.django_db
def test_partial_play_forfeit_wdl_follows_points_not_goals():
    """A FORFEITED match can carry partial-play goals (e.g. 3:1 when
    the forfeit happened mid-play). The points column is the sporting
    SSOT per spec §5.2 — if the home side is ahead on goals but the
    AWAY side was awarded the forfeit win, the away side gets W and
    home gets L. Goals-first W/D/L would fabricate the wrong winner.

    Construction: the model's _record_forfeit_shape_errors validator
    only pins the points pair to (points_win, 0) or (0, points_win);
    goals are free. So: 3:1 home-ahead goals with (0, points_win)
    = away-side forfeit win is valid. Bypass ``Match.save()`` on the
    shape check by writing through the model path (it accepts this
    shape since forfeit validation focuses on points + reporter)."""
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")
    for team in (a, b):
        StageEntryFactory(stage=stage, team=team)

    reporter = UserFactory()
    t = stage.league.tournament
    m = MatchFactory(stage=stage, home_team=a, away_team=b)
    m.status = Match.Status.FORFEITED
    m.home_goals = 3  # A was ahead when forfeit happened
    m.away_goals = 1
    m.home_points = 0  # but A is the forfeiting side — B got the win
    m.away_points = t.points_win
    m.reported_by = reporter
    m.reported_at = timezone.now()
    m.save()

    rows = compute(stage)
    row_a = next(r for r in rows if r.team == a)
    row_b = next(r for r in rows if r.team == b)
    # W/L follows POINTS on forfeit statuses even though goals (3 vs 1)
    # would give A the goal-based win.
    assert row_a.won == 0 and row_a.lost == 1
    assert row_b.won == 1 and row_b.lost == 0
    # Goals + points columns still reflect the persisted values.
    assert row_a.goals_for == 3 and row_a.goals_against == 1
    assert row_b.goals_for == 1 and row_b.goals_against == 3
    assert row_a.points == 0 and row_b.points == t.points_win


@pytest.mark.django_db
def test_placeholder_match_with_null_team_does_not_contribute():
    """Match.home_team and Match.away_team are nullable (placeholder
    rows during pre-bracket/Swiss fill). If a scored non-bye row has
    one team null it must not contribute to the remaining side's
    standings — folding one-sided desyncs from ``_index_h2h`` (which
    correctly excludes these rows) and would credit ghost matches.

    Using bulk update to bypass save() since Match.save() would reject
    a SCHEDULED → COMPLETED transition with a null team on the host
    form path; the concern is defensive against bulk / import paths."""
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A")
    StageEntryFactory(stage=stage, team=a)

    reporter = UserFactory()
    t = stage.league.tournament
    m = MatchFactory(stage=stage, home_team=a)
    # Set placeholder fields directly so the initial save path permits
    # the away_team override further down. MatchFactory gives both
    # teams; null the away via bulk update after save().
    m.status = Match.Status.COMPLETED
    m.home_goals = 3
    m.away_goals = 0
    m.home_points = t.points_win
    m.away_points = 0
    m.reported_by = reporter
    m.reported_at = timezone.now()
    m.save()
    Match.objects.filter(pk=m.pk).update(away_team=None)

    rows = compute(stage)
    row_a = next(r for r in rows if r.team == a)
    # A's row is untouched — the orphan match with a null opponent is
    # skipped in fold and in H2H.
    assert row_a.played == 0
    assert row_a.won == 0 and row_a.lost == 0 and row_a.drawn == 0
    assert row_a.goals_for == 0 and row_a.goals_against == 0
    assert row_a.points == 0


@pytest.mark.django_db
def test_wdl_uses_goals_when_points_scheme_does_not_distinguish():
    """If Tournament.points_win is 0 (or any scheme where win/loss
    points collapse), a regular 1:0 completed match still folds as
    W/L because W/D/L uses GOALS first and POINTS only as a tiebreak.
    A points-only classifier would call it a draw — that's wrong."""
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")
    for team in (a, b):
        StageEntryFactory(stage=stage, team=team)

    # Degenerate scheme: every result awards zero points. The model
    # allows it (PositiveSmallIntegerField + default 3/1/0).
    t = stage.league.tournament
    t.points_win = 0
    t.points_draw = 0
    t.points_loss = 0
    t.save()

    _complete(MatchFactory(stage=stage, home_team=a, away_team=b), 1, 0)

    rows = compute(stage)
    row_a = next(r for r in rows if r.team == a)
    row_b = next(r for r in rows if r.team == b)
    # Goals decide W/L even though points are identical (both zero).
    assert row_a.won == 1 and row_a.lost == 0 and row_a.drawn == 0
    assert row_b.won == 0 and row_b.lost == 1 and row_b.drawn == 0
    # Points are both zero — the scheme awarded nothing.
    assert row_a.points == 0 and row_b.points == 0


@pytest.mark.django_db
def test_bulk_update_null_points_on_forfeit_does_not_fabricate_winner():
    """A WITHDRAWN_FORFEIT row is pinned to 0:0 goals by the model
    CheckConstraint. If a bulk path nulls its points, compute() must
    NOT derive a draw from the 0:0 goals — doing so would silently
    turn a real forfeit loss into a draw for the withdrawn side and
    erase the points_win that the non-withdrawing side earned.
    Malformed data contributes zeros; the row's played counter still
    bumps because the match is in _STAT_STATUSES, but no points or
    sporting W/D/L are fabricated from the pinned goals."""
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")
    for team in (a, b):
        StageEntryFactory(stage=stage, team=team)

    reporter = UserFactory()
    t = stage.league.tournament
    m = Match.objects.create(
        stage=stage,
        sequence=9000,
        home_team=a,
        away_team=b,
        home_goals=0,
        away_goals=0,
        home_points=t.points_win,
        away_points=0,
        status=Match.Status.WITHDRAWN_FORFEIT,
        reported_by=reporter,
        reported_at=timezone.now(),
    )
    # Bulk-null the points, bypassing Match.save()'s canonicalisation.
    Match.objects.filter(pk=m.pk).update(home_points=None, away_points=None)

    rows = compute(stage)
    row_a = next(r for r in rows if r.team == a)
    row_b = next(r for r in rows if r.team == b)
    # No points fabricated. No sporting W/D/L either — the status
    # makes the match ineligible for goal-based derivation. played
    # still increments (the row is in _STAT_STATUSES).
    assert row_a.points == 0 and row_b.points == 0
    assert row_a.won == 0 and row_b.won == 0
    assert row_a.lost == 0 and row_b.lost == 0
    # played bumps because the match matched _STAT_STATUSES, but the
    # goal/point totals are all zero — the malformed row contributes
    # nothing meaningful.
    assert row_a.played == 1 and row_b.played == 1


@pytest.mark.django_db
def test_bulk_update_null_points_does_not_crash():
    """A bulk ``QuerySet.update`` that bypasses ``Match.save()`` can
    leave a completed row with persisted goals but null points (the DB
    ``points_paired`` constraint only requires both columns null or
    both set, not non-null on completed rows). ``compute`` must fall
    back to deriving points from the tournament's scheme + goals so
    standings never raise TypeError on arithmetic."""
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")
    for team in (a, b):
        StageEntryFactory(stage=stage, team=team)

    # Build a completed match the normal way, then bulk-null its points.
    m = _complete(MatchFactory(stage=stage, home_team=a, away_team=b), 2, 1)
    Match.objects.filter(pk=m.pk).update(home_points=None, away_points=None)

    rows = compute(stage)
    t = stage.league.tournament
    row_a = next(r for r in rows if r.team == a)
    row_b = next(r for r in rows if r.team == b)
    # Points are derived from tournament scheme + goal comparison —
    # identical to what Match._auto_points would have produced.
    assert row_a.points == t.points_win
    assert row_b.points == t.points_loss
    assert row_a.won == 1 and row_b.lost == 1


@pytest.mark.django_db
def test_h2h_recursion_splits_partial_tie():
    """Per issue #21 acceptance, H2H recursion fires when the first
    pass produces a still-tied subgroup strictly smaller than the
    original tied set. Construction: three teams A, B, C all tied on
    (points, GD); H2H-GD within {A, B, C} puts A clearly first and
    leaves {B, C} tied on H2H stats. Recursion on {B, C} re-computes
    H2H against only their own direct match (B beat C 2:0) and
    resolves the subgroup without touching the fallback.

    Start numbers are arranged so that WITHOUT recursion the fallback
    would order C before B (C has the lower start_number); WITH
    recursion the H2H rung correctly orders B before C. The test
    asserts the H2H-driven ordering plus resolved_by_fallback=False
    to distinguish the two paths.
    """
    stage = StageFactory()
    # start_number set so fallback would pick C over B if recursion
    # weren't happening — the assertion pins recursion via ordering AND
    # via resolved_by_fallback=False.
    a = TeamFactory(league=stage.league, name="A", start_number=10)
    b = TeamFactory(league=stage.league, name="B", start_number=5)
    c = TeamFactory(league=stage.league, name="C", start_number=4)
    d = TeamFactory(league=stage.league, name="D", start_number=20)  # not tied
    for team in (a, b, c, d):
        StageEntryFactory(stage=stage, team=team)

    # A, B, C play a 3-way subset so that after H2H-GD they split into
    # {A} (clear) and {B, C} (tied on H2H points AND H2H GD vs A+C and
    # A+B respectively).
    _complete(MatchFactory(stage=stage, home_team=a, away_team=b), 3, 0)
    _complete(MatchFactory(stage=stage, home_team=c, away_team=a), 1, 0)
    _complete(MatchFactory(stage=stage, home_team=b, away_team=c), 2, 0)
    # Matches vs D tuned so A, B, C all end overall at 2W-1L, GD=+4.
    _complete(MatchFactory(stage=stage, home_team=a, away_team=d), 2, 0)
    _complete(MatchFactory(stage=stage, home_team=b, away_team=d), 5, 0)
    _complete(MatchFactory(stage=stage, home_team=c, away_team=d), 5, 0)

    rows = compute(stage)
    # Top 3 are the tied set; D is last.
    assert [r.team for r in rows] == [a, b, c, d]
    # A, B, C identical on overall (points, GD).
    assert len({r.points for r in rows[:3]}) == 1
    assert len({r.goal_diff for r in rows[:3]}) == 1
    # Recursion resolved B > C via the direct B-vs-C fixture; fallback
    # would have ordered C (start_number=4) before B (start_number=5).
    row_a = next(r for r in rows if r.team == a)
    row_b = next(r for r in rows if r.team == b)
    row_c = next(r for r in rows if r.team == c)
    assert row_b.rank < row_c.rank
    assert row_b.resolved_by_fallback is False
    assert row_c.resolved_by_fallback is False
    # The TOP-level H2H pass was computed against {A, B, C} so all
    # three rows carry stats from the same scope (codex round 2 #3).
    # A split clear on H2H-GD (+2); B and C were tied on the top-level
    # pass at (h2h_points=pw+pl, h2h_goal_diff=-1) before recursion
    # re-resolved them via the {B, C} direct fixture.
    t = stage.league.tournament
    assert row_a.h2h_points == t.points_win + t.points_loss
    assert row_a.h2h_goal_diff == 2
    assert row_b.h2h_points == t.points_win + t.points_loss
    assert row_c.h2h_points == t.points_win + t.points_loss
    assert row_b.h2h_goal_diff == row_c.h2h_goal_diff == -1
