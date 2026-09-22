"""soccer.standings.compute: points -> GD -> recursive H2H -> deterministic fallback.

Default scoring is win 3 / loss 0 and a bye is 10:0.
"""

import pytest

from core.models import StageEntry
from core.tests.factories import StageEntryFactory, StageFactory, TeamFactory
from soccer.models import Match
from soccer.standings import Row, compute
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory, report_match

pytestmark = pytest.mark.django_db

WIN, LOSS = 3, 0


def _stage(*names, **team_attrs):
    """Stage with one active entry per name; ``team_attrs`` maps a name to Team fields."""
    stage = StageFactory()
    teams = {}
    for name in names:
        teams[name] = TeamFactory(league=stage.league, name=name, **team_attrs.get(name, {}))
        StageEntryFactory(stage=stage, team=teams[name])
    return stage, teams


def _play(stage, teams, *results, **match_fields):
    """``("A", "B", 3, 1)`` completes a fresh A-vs-B match 3:1."""
    return [
        report_match(
            MatchFactory(stage=stage, home_team=teams[home], away_team=teams[away], **match_fields),
            home_goals,
            away_goals,
        )
        for home, away, home_goals, away_goals in results
    ]


def _bye(stage, team, sequence=9000):
    return Match.objects.create(stage=stage, sequence=sequence, home_team=team, is_bye=True)


def _by_name(stage, group=None):
    return {row.team.name: row for row in compute(stage, group)}


def _stats(row):
    return (row.played, row.won, row.drawn, row.lost, row.goals_for, row.goals_against, row.points)


def test_row_defaults_and_slots():
    row = Row(team=None)
    assert _stats(row) == (0,) * 7
    assert (row.goal_diff, row.h2h_points, row.h2h_goal_diff, row.rank) == (0, 0, 0, 0)
    assert row.qualifies is False
    assert row.resolved_by_fallback is False
    with pytest.raises(AttributeError):
        row.typo = 1


def test_empty_stage_and_unplayed_entry():
    assert compute(StageFactory()) == []
    stage, _ = _stage("A")
    [row] = compute(stage)
    assert (row.team.name, row.rank, row.played, row.qualifies) == ("A", 1, 0, False)


@pytest.mark.parametrize(
    ("teams", "results", "order", "fallback", "h2h"),
    [
        pytest.param({}, [("A", "B", 3, 1)], "AB", "", None, id="points"),
        pytest.param(
            {}, [("A", "B", 5, 1), ("B", "C", 3, 1), ("C", "A", 2, 0)], "ACB", "", None, id="gd"
        ),
        pytest.param(
            # A and B tie on (points, GD) against a non-tied bystander; A beat B.
            {},
            [
                ("A", "B", 1, 0),
                ("A", "C", 3, 0),
                ("D", "A", 2, 0),
                ("B", "C", 2, 0),
                ("B", "D", 1, 0),
                ("C", "D", 2, 1),
            ],
            "ABDC",
            "",
            {"A": (WIN, 1), "B": (LOSS, -1)},
            id="h2h-points",
        ),
        pytest.param(
            {},
            [
                ("A", "B", 2, 0),
                ("B", "C", 2, 0),
                ("C", "A", 1, 0),
                ("A", "D", 1, 0),
                ("B", "D", 2, 0),
                ("C", "D", 3, 0),
            ],
            "ABCD",
            "",
            {"A": (WIN, 1), "B": (WIN, 0), "C": (WIN, -1)},
            id="h2h-goal-diff",
        ),
        pytest.param(
            # Without recursion the fallback would put C (start 4) above B (start 5).
            {"A": {"start_number": 10}, "B": {"start_number": 5}, "C": {"start_number": 4}},
            [
                ("A", "B", 3, 0),
                ("C", "A", 1, 0),
                ("B", "C", 2, 0),
                ("A", "D", 2, 0),
                ("B", "D", 5, 0),
                ("C", "D", 5, 0),
            ],
            "ABCD",
            "",
            {"A": (WIN, 2), "B": (WIN, -1), "C": (WIN, -1)},
            id="h2h-recursion-on-smaller-subtie",
        ),
        pytest.param(
            {"A": {"start_number": 1}, "B": {"start_number": 2}, "C": {"start_number": 3}},
            [("A", "B", 1, 0), ("B", "C", 1, 0), ("C", "A", 1, 0)],
            "ABC",
            "BC",
            {"A": (WIN, 0), "B": (WIN, 0), "C": (WIN, 0)},
            id="three-cycle-fallback",
        ),
        pytest.param(
            # NULL start_number / seed sort last; team id breaks the rest.
            {"A": {"start_number": 5}, "B": {"seed": 1}},
            [("A", "B", 1, 0), ("B", "C", 1, 0), ("C", "A", 1, 0)],
            "ABC",
            "BC",
            None,
            id="fallback-nulls-last",
        ),
        pytest.param(
            # Both legs count towards H2H; symmetric legs stay tied.
            {"A": {"start_number": 1}, "B": {"start_number": 2}},
            [("A", "B", 2, 1), ("B", "A", 2, 1)],
            "AB",
            "B",
            {"A": (WIN + LOSS, 0), "B": (WIN + LOSS, 0)},
            id="two-legs-fallback",
        ),
    ],
)
def test_tiebreak_ladder(teams, results, order, fallback, h2h):
    stage, by_name = _stage(*sorted({name for r in results for name in r[:2]}), **teams)
    _play(stage, by_name, *results)
    rows = compute(stage)
    assert "".join(row.team.name for row in rows) == order
    assert [row.rank for row in rows] == list(range(1, len(rows) + 1))
    assert {row.team.name for row in rows if row.resolved_by_fallback} == set(fallback)
    if h2h:
        got = {row.team.name: (row.h2h_points, row.h2h_goal_diff) for row in rows}
        assert {name: got[name] for name in h2h} == h2h


def test_points_only_ranking_folds_every_counter():
    stage, teams = _stage("A", "B")
    _play(stage, teams, ("A", "B", 3, 1))
    rows = _by_name(stage)
    assert _stats(rows["A"]) == (1, 1, 0, 0, 3, 1, WIN)
    assert _stats(rows["B"]) == (1, 0, 0, 1, 1, 3, LOSS)
    assert (rows["A"].goal_diff, rows["B"].goal_diff) == (2, -2)


def test_bye_counts_as_a_ten_nil_win():
    stage, teams = _stage("A", "B")
    _bye(stage, teams["A"])
    row = _by_name(stage)["A"]
    assert _stats(row) == (1, 1, 0, 0, 10, 0, WIN)
    assert row.goal_diff == 10


def test_byes_are_not_head_to_head():
    stage, teams = _stage("A", "B", "C", A={"start_number": 1}, B={"start_number": 2})
    _play(stage, teams, ("A", "C", 0, 0), ("B", "C", 0, 0))
    _bye(stage, teams["A"], 9000)
    _bye(stage, teams["B"], 9001)
    rows = _by_name(stage)
    assert rows["A"].rank < rows["B"].rank
    assert rows["A"].h2h_points == rows["B"].h2h_points == 0
    assert (rows["A"].resolved_by_fallback, rows["B"].resolved_by_fallback) == (False, True)


@pytest.mark.parametrize(
    ("status", "goals", "points", "home", "away"),
    [
        # W/D/L follows points on forfeits, even against partial-play goals.
        (Match.Status.FORFEITED, (0, 0), (WIN, 0), (1, 1, 0, 0, 0, 0, WIN), (1, 0, 0, 1, 0, 0, 0)),
        (Match.Status.FORFEITED, (3, 1), (0, WIN), (1, 0, 0, 1, 3, 1, 0), (1, 1, 0, 0, 1, 3, WIN)),
        (
            Match.Status.WITHDRAWN_FORFEIT,
            (0, 0),
            (WIN, 0),
            (1, 1, 0, 0, 0, 0, WIN),
            (1, 0, 0, 1, 0, 0, 0),
        ),
        # Explicit completed points override the auto points from goals.
        (Match.Status.COMPLETED, (3, 0), (WIN, 0), (1, 1, 0, 0, 3, 0, WIN), (1, 0, 0, 1, 0, 3, 0)),
    ],
)
def test_reported_points_drive_the_fold(status, goals, points, home, away):
    stage, teams = _stage("A", "B")
    match = MatchFactory(stage=stage, home_team=teams["A"], away_team=teams["B"])
    report_match(match, *goals, status=status, home_points=points[0], away_points=points[1])
    stage.league.tournament.points_loss = 1  # stored points must win over the scheme
    stage.league.tournament.save()
    rows = _by_name(stage)
    assert (_stats(rows["A"]), _stats(rows["B"])) == (home, away)


def test_withdrawn_team_stays_in_the_table():
    stage, teams = _stage("A", "B")
    StageEntry.objects.filter(team=teams["B"]).update(status=StageEntry.Status.WITHDRAWN)
    _play(stage, teams, ("A", "B", 3, 0))
    match = MatchFactory(stage=stage, home_team=teams["A"], away_team=teams["B"])
    report_match(match, 0, 0, status=Match.Status.WITHDRAWN_FORFEIT, home_points=WIN, away_points=0)
    rows = _by_name(stage)
    assert _stats(rows["A"]) == (2, 2, 0, 0, 3, 0, 2 * WIN)
    assert _stats(rows["B"]) == (2, 0, 0, 2, 0, 3, LOSS)


def test_cancelled_match_does_not_count():
    stage, teams = _stage("A", "B")
    match = MatchFactory(stage=stage, home_team=teams["A"], away_team=teams["B"])
    match.status = Match.Status.CANCELLED
    match.save()
    assert {_stats(row) for row in compute(stage)} == {(0,) * 7}


def test_group_filter_isolates_entries_and_matches():
    stage = StageFactory()
    teams = {}
    for name, group in (("A", 1), ("B", 1), ("C", 2), ("D", 2)):
        teams[name] = TeamFactory(league=stage.league, name=name)
        StageEntryFactory(stage=stage, team=teams[name], group=group)
    _play(stage, teams, ("A", "B", 2, 0), group=1)
    _play(stage, teams, ("C", "D", 5, 0), group=2)
    assert [row.team.name for row in compute(stage, group=1)] == ["A", "B"]
    assert [row.team.name for row in compute(stage, group=2)] == ["C", "D"]
    assert _by_name(stage, group=1)["A"].goals_for == 2


def test_qualifies_follows_num_qualifiers():
    stage, teams = _stage("A", "B", "C")
    _play(stage, teams, ("A", "B", 2, 0), ("A", "C", 2, 0), ("B", "C", 2, 0))
    assert [row.qualifies for row in compute(stage)] == [False] * 3
    SoccerStageConfigFactory(stage=stage, num_qualifiers=2)
    assert [row.qualifies for row in compute(stage)] == [True, True, False]


def test_goals_decide_wdl_when_the_scheme_awards_no_points():
    stage, teams = _stage("A", "B")
    tournament = stage.league.tournament
    tournament.points_win = tournament.points_draw = tournament.points_loss = 0
    tournament.save()
    _play(stage, teams, ("A", "B", 1, 0))
    rows = _by_name(stage)
    assert _stats(rows["A"]) == (1, 1, 0, 0, 1, 0, 0)
    assert _stats(rows["B"]) == (1, 0, 0, 1, 0, 1, 0)


class TestBulkPathShapes:
    """Rows written with ``update()`` bypass Match.save(); compute must not crash or invent."""

    def test_completed_row_with_null_points_derives_them_from_goals(self):
        stage, teams = _stage("A", "B")
        [match] = _play(stage, teams, ("A", "B", 2, 1))
        Match.objects.filter(pk=match.pk).update(home_points=None, away_points=None)
        rows = _by_name(stage)
        assert (rows["A"].points, rows["B"].points) == (WIN, LOSS)
        assert (rows["A"].won, rows["B"].lost) == (1, 1)

    def test_forfeit_with_null_points_is_skipped_entirely(self):
        stage, teams = _stage("A", "B")
        match = MatchFactory(stage=stage, home_team=teams["A"], away_team=teams["B"])
        report_match(
            match, 0, 0, status=Match.Status.WITHDRAWN_FORFEIT, home_points=WIN, away_points=0
        )
        Match.objects.filter(pk=match.pk).update(home_points=None, away_points=None)
        assert {_stats(row) for row in compute(stage)} == {(0,) * 7}

    def test_scored_row_with_a_null_team_is_skipped(self):
        stage, teams = _stage("A", "B")
        [match] = _play(stage, teams, ("A", "B", 3, 0))
        Match.objects.filter(pk=match.pk).update(away_team=None)
        assert _stats(_by_name(stage)["A"]) == (0,) * 7
