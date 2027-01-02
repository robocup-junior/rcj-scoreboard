"""Buchholz: the opponents' points added up, and how byes, forfeits and withdrawals count."""

import pytest

from core.models import StageEntry
from core.tests.factories import StageEntryFactory, StageFactory, StageRoundFactory, TeamFactory
from soccer.models import Match
from soccer.results.buchholz import buchholz
from soccer.results.standings import compute
from soccer.tests.factories import MatchFactory, report_match

# A Swiss stage of three rounds: team 2 lost in round 1 and withdrew; 4 and 3 then had a bye.
_SWISS = [(1, 2, 1), (3, 4, 1), (1, 3, 2), (4, None, 2), (1, 4, 3), (3, None, 3)]
_SWISS_POINTS = {1: 7, 2: 0, 3: 7, 4: 3}


@pytest.mark.parametrize(
    ("points", "games", "withdrawn", "expected"),
    [
        pytest.param(
            {1: 3, 2: 3, 3: 3, 4: 0},
            [(1, 3, None), (2, 4, None), (3, 4, None)],
            (),
            {1: 3, 2: 0, 3: 3, 4: 6},
            id="each opponent counts with its points",
        ),
        pytest.param(
            {1: 4, 2: 1}, [(1, 2, None), (2, 1, None)], (), {1: 2, 2: 8}, id="twice when met twice"
        ),
        pytest.param(
            {1: 6, 2: 0},
            [(1, 2, 1), (1, None, 2)],
            (),
            {1: 6, 2: 6},
            id="a bye is an opponent with the team's own points",
        ),
        pytest.param(
            _SWISS_POINTS,
            _SWISS,
            (),
            {1: 10, 2: 7, 3: 17, 4: 17},
            id="swiss without a withdrawal",
        ),
        pytest.param(
            _SWISS_POINTS,
            _SWISS,
            (2,),
            # Rounds 2 and 3 count as draws for team 2, so team 1 gets 2 more; 2's own stays.
            {1: 12, 2: 7, 3: 17, 4: 17},
            id="a withdrawn opponent draws the rounds after its last match",
        ),
        pytest.param(
            {1: 3, 2: 0, 3: 3},
            [(1, 2, 1), (3, None, 2)],
            (2,),
            {1: 0, 2: 3, 3: 3},
            id="a round with only its bye reported is not played yet",
        ),
        pytest.param(
            {1: 3, 2: 0},
            [(1, 2, None)],
            (2,),
            {1: 0, 2: 3},
            id="no rounds, nothing added for a withdrawal",
        ),
        pytest.param({1: 3}, [(1, 9, None)], (), {1: 0}, id="an opponent outside the table"),
    ],
)
def test_buchholz(points, games, withdrawn, expected):
    played = [(*game, False) for game in games]
    assert buchholz(points, played, withdrawn=withdrawn, points_draw=1) == expected


# Team 1 won the match against team 2 by forfeit and has 7 points, team 2 has 1.
@pytest.mark.parametrize(
    ("team", "expected"),
    [
        pytest.param(1, 1, id="a forfeit win adds the scheduled opponent's points"),
        pytest.param(2, 7, id="a forfeit loss adds the scheduled opponent's points"),
    ],
)
def test_buchholz_of_a_forfeit(team, expected):
    assert buchholz({1: 7, 2: 1}, [(1, 2, None, True)])[team] == expected


@pytest.mark.django_db
def test_the_table_feeds_buchholz_its_byes_forfeits_and_withdrawn_teams():
    stage = StageFactory(stage_type="swiss")
    league = stage.league
    league.tiebreak_order = ["buchholz"]
    league.points_draw = 2
    league.save()
    first, second = (StageRoundFactory(stage=stage, index=i) for i in (1, 2))
    teams = {name: TeamFactory(league=league, name=name) for name in ("Ada", "Bo", "Cy", "Di")}
    entries = {name: StageEntryFactory(stage=stage, team=team) for name, team in teams.items()}

    def match(home, away, stage_round):
        return MatchFactory(
            stage=stage, home_team=teams[home], away_team=teams[away], stage_round=stage_round
        )

    report_match(match("Ada", "Bo", first), 2, 0)
    report_match(
        match("Cy", "Di", first),
        3,
        0,
        status=Match.Status.FORFEITED,
        home_points=3,
        away_points=0,
    )
    entries["Bo"].status = StageEntry.Status.WITHDRAWN
    entries["Bo"].save()
    report_match(match("Ada", "Cy", second), 1, 1)
    Match.objects.create(
        stage=stage, sequence=99, home_team=teams["Di"], is_bye=True, stage_round=second
    )

    rows = compute(stage)

    # Ada: Bo's 0 plus a draw (2) for round 2, and Cy's 5. Cy: Di's 3 from the forfeit, and
    # Ada's 5. Di: Cy's 5 and its own 3 for the bye. Bo: Ada's 5.
    assert [(r.team.name, r.points, r.buchholz) for r in rows] == [
        ("Cy", 5, 8),
        ("Ada", 5, 7),
        ("Di", 3, 8),
        ("Bo", 0, 5),
    ]
    assert not any(r.shared for r in rows)
