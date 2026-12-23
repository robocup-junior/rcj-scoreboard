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


def _soccer_league(tournament, abbrev):
    league = LeagueFactory(tournament=tournament, abbrev=abbrev, league_type="soccer")
    return league, StageFactory(league=league, stage_type="round_robin")


def test_soccer_tables_places_overrides_awards_and_interview_points(
    tournament, league, stage, host
):
    # Group places and organizer overrides are distinct.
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

    # A league starts with the final places, then shows the earlier points.
    league, stage = _soccer_league(tournament, "L2")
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

    # The overall table includes the award breakdown, and computed interview points.
    league, stage = _soccer_league(tournament, "L3")
    a, b = entered_teams(stage, "Alpha", "Beta")
    completed(stage, a, b, 2, 0)
    AwardScore.objects.create(team=a, criterion=AwardScore.Criterion.INTERVIEW, points=3)
    (table,) = standings_tables(league, None, HOST, overall=True)
    assert table.rows[0] == ["1", "Alpha", "30", "0", "3", "0", "0", "33"]
    from interviews.tests.factories import InterviewFactory, interviewer_user, score_by_title

    league = LeagueFactory(tournament=tournament, abbrev="L4")
    team = TeamFactory(league=league, name="Alpha")
    interview = InterviewFactory(league=league)
    # 11 of 22 rubric points: half of the default interview maximum of 5, nothing typed in.
    person = interviewer_user(tournament)
    score_by_title(interview, team, person, {"Design": 6, "Code": 5, "Teamwork": 0})
    (table,) = standings_tables(league, None, HOST, overall=True)
    assert table.headers[4] == "Interview"
    assert table.rows[0][4] == "2.50"

    # An undefined score exports dashes, not zeros.
    from documents.tests.scoring_helpers import give_empty_graph

    league = LeagueFactory(tournament=tournament, abbrev="L5")
    give_empty_graph(league)
    TeamFactory(league=league, name="Alpha")
    TeamFactory(league=league, name="Beta")
    (soccer,) = standings_tables(league, None, HOST, overall=True)
    assert [(row[0], row[1], row[-1]) for row in soccer.rows] == [
        ("—", "Alpha", "—"),
        ("—", "Beta", "—"),
    ]


def test_rescue_tables_hide_internal_columns_and_export_dashes_for_undefined_scores(tournament):
    from documents.tests.scoring_helpers import give_empty_graph

    def rescue(abbrev):
        return LeagueFactory(tournament=tournament, league_type="rescue", abbrev=abbrev)

    # Only the stage ranking includes unpublished rounds.
    league = rescue("R1")
    stage = StageFactory(league=league, league_app="rescue", stage_type="line")
    team = TeamFactory(league=league, name="Alpha")
    for score, name in [(200, "R2"), (90, "R1")]:
        rnd = RescueRoundFactory(stage=stage, name=name)
        RescueRunFactory(
            stage=stage, team=team, round=rnd, score=score, status=RescueRun.Status.SCORED
        )
    save_published_rounds(stage, [rnd.pk])
    (published,) = standings_tables(league, None, HOST)
    (internal,) = standings_tables(league, stage, HOST)
    assert published.headers == ["Team", "R1"]
    assert published.rows == [["Alpha", "90"]]
    # The default Line counting: the mean of the normalized best 7, R2 included: (1 + 0.45) / 2.
    assert internal.rows[0][:3] == ["1", "Alpha", "0.73"]

    # The overall of a rescue league omits the internal breakdown.
    league = rescue("R2")
    StageFactory(league=league, league_app="rescue", stage_type="line")
    TeamFactory(league=league, name="Alpha")
    set_overall_published(league, True)
    (public,) = standings_tables(league, None, HOST)
    (internal,) = standings_tables(league, None, HOST, overall=True)
    assert public.rows == [["—", "Alpha", "0.00"]]
    assert internal.rows == [["—", "Alpha", "0.00", "0.00 (incomplete)"]]

    # An undefined score exports dashes, not zeros.
    league = rescue("R3")
    give_empty_graph(league)
    StageFactory(league=league, league_app="rescue", stage_type="line")
    TeamFactory(league=league, name="Alpha")
    set_overall_published(league, True)
    (public,) = standings_tables(league, None, HOST)
    (internal,) = standings_tables(league, None, HOST, overall=True)
    assert public.rows == [["—", "Alpha", "—"]]
    assert internal.rows == [["—", "Alpha", "0.00", "—"]]

    # A challenge exports the raw score for this stage.
    league = rescue("R4")
    challenge = StageFactory(league=league, league_app="rescue", stage_type="technical_challenge")
    team = TeamFactory(league=league, name="Alpha")
    RescueTechnicalChallengeScore.objects.create(stage=challenge, team=team, score=45)
    (table,) = standings_tables(league, challenge, HOST)
    assert table.rows == [["Alpha", "45.00"]]
