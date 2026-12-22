"""Which rows staff can print from each standings page."""

import pytest

from core.roles import Cap
from core.standings_pdf.tables import standings_tables
from core.tests.factories import LeagueFactory, StageEntryFactory, StageFactory, TeamFactory
from rescue.models import RescueRun, RescueTechnicalChallengeScore
from rescue.publishing import save_published_rounds, set_overall_published
from rescue.tests.factories import RescueRoundFactory, RescueRunFactory
from soccer.fixtures import generate_single_elim
from soccer.models import AwardScore
from soccer.results.place_overrides import set_override
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory, report_match
from soccer.tests.standings_views_helpers import completed, entered_teams

pytestmark = pytest.mark.django_db

HOST = frozenset(Cap)


def test_group_places_and_organizer_overrides_are_distinct(league, stage, host):
    a, b = entered_teams(stage, "Alpha", "Beta", group=1)
    completed(stage, a, b, 1, 1, group=1)
    # The final table is not ready yet, but this override already differs from public places.
    MatchFactory(stage=stage, home_team=b, away_team=a, group=1)
    set_override(stage, b, 1, "Private explanation", host)

    group, merged = standings_tables(league, stage, HOST)
    assert [row[0] for row in group.rows] == ["1=", "1="]
    assert merged.rows[0] == ["1", "Beta", "1", "0", "1", "0", "1", "1", "0", "1"]
    assert "Internal" in merged.title
    assert "Private explanation" not in str(merged)


def test_league_starts_with_final_places_then_shows_the_earlier_points(league, stage):
    a, b = entered_teams(stage, "Alpha", "Beta")
    completed(stage, a, b, 2, 0)
    final = StageFactory(league=league, stage_type="single_elim", order=stage.order + 1)
    SoccerStageConfigFactory(stage=final, se_bracket_size=2)
    for seed, team in enumerate((a, b), 1):
        StageEntryFactory(stage=final, team=team, seed=seed)
    (match,) = generate_single_elim(final)
    report_match(match, 1, 2)

    places, points = standings_tables(league, None, HOST)
    assert places.rows[0][:2] == ["1", "Beta"]
    assert points.rows[0][:2] == ["1", "Alpha"]


def test_soccer_overall_includes_the_award_breakdown(league, stage):
    a, b = entered_teams(stage, "Alpha", "Beta")
    completed(stage, a, b, 2, 0)
    AwardScore.objects.create(team=a, criterion=AwardScore.Criterion.INTERVIEW, points=3)
    (table,) = standings_tables(league, None, HOST, overall=True)
    assert table.rows[0] == ["1", "Alpha", "30", "0", "3", "0", "0", "33"]


def test_soccer_overall_shows_computed_interview_points(league):
    from interviews.tests.factories import InterviewFactory, interviewer_user, score_by_title

    team = TeamFactory(league=league, name="Alpha")
    interview = InterviewFactory(league=league)
    # 11 of 22 rubric points: half of the default interview maximum of 5, nothing typed in.
    person = interviewer_user(league.tournament)
    score_by_title(interview, team, person, {"Design": 6, "Code": 5, "Teamwork": 0})
    (table,) = standings_tables(league, None, HOST, overall=True)
    assert table.headers[4] == "Interview"
    assert table.rows[0][4] == "2.50"


@pytest.fixture
def rescue_league(tournament):
    return LeagueFactory(tournament=tournament, league_type="rescue")


def test_only_the_stage_ranking_includes_unpublished_rounds(rescue_league):
    stage = StageFactory(league=rescue_league, league_app="rescue", stage_type="line")
    team = TeamFactory(league=rescue_league, name="Alpha")
    for score, name in [(200, "R2"), (90, "R1")]:
        rnd = RescueRoundFactory(stage=stage, name=name)
        RescueRunFactory(
            stage=stage, team=team, round=rnd, score=score, status=RescueRun.Status.SCORED
        )
    save_published_rounds(stage, [rnd.pk])

    (published,) = standings_tables(rescue_league, None, HOST)
    (internal,) = standings_tables(rescue_league, stage, HOST)
    assert published.headers == ["Team", "R1"]
    assert published.rows == [["Alpha", "90"]]
    # The default Line counting: the mean of the normalized best 7, R2 included: (1 + 0.45) / 2.
    assert internal.rows[0][:3] == ["1", "Alpha", "0.73"]


def test_rescue_league_overall_omits_internal_breakdown(rescue_league):
    StageFactory(league=rescue_league, league_app="rescue", stage_type="line")
    TeamFactory(league=rescue_league, name="Alpha")
    set_overall_published(rescue_league, True)
    (public,) = standings_tables(rescue_league, None, HOST)
    (internal,) = standings_tables(rescue_league, None, HOST, overall=True)
    assert public.rows == [["—", "Alpha", "0.00"]]
    assert internal.rows == [["—", "Alpha", "0.00", "0.00 (incomplete)"]]


def test_an_undefined_score_exports_dashes_not_zeros(league, rescue_league):
    from documents.tests.scoring_helpers import give_empty_graph

    give_empty_graph(rescue_league)
    StageFactory(league=rescue_league, league_app="rescue", stage_type="line")
    TeamFactory(league=rescue_league, name="Alpha")
    set_overall_published(rescue_league, True)
    (public,) = standings_tables(rescue_league, None, HOST)
    (internal,) = standings_tables(rescue_league, None, HOST, overall=True)
    assert public.rows == [["—", "Alpha", "—"]]
    assert internal.rows == [["—", "Alpha", "0.00", "—"]]

    give_empty_graph(league)
    TeamFactory(league=league, name="Alpha")
    TeamFactory(league=league, name="Beta")
    (soccer,) = standings_tables(league, None, HOST, overall=True)
    assert [(row[0], row[1], row[-1]) for row in soccer.rows] == [
        ("—", "Alpha", "—"),
        ("—", "Beta", "—"),
    ]


def test_challenge_exports_the_raw_score_for_this_stage(rescue_league):
    stage = StageFactory(
        league=rescue_league, league_app="rescue", stage_type="technical_challenge"
    )
    team = TeamFactory(league=rescue_league, name="Alpha")
    RescueTechnicalChallengeScore.objects.create(stage=stage, team=team, score=45)
    (table,) = standings_tables(rescue_league, stage, HOST)
    assert table.rows == [["Alpha", "45.00"]]
