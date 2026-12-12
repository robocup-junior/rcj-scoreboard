"""The Soccer Ranking page: who may open it, the archive lock, the Overall total in points (the
award total of old) and what the Documents tab changes in it."""

from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from documents.models import RankingSettings
from documents.tests.scoring_helpers import _scored_document
from soccer.models import AwardScore
from soccer.results import award_ranking as ar
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db

TABS = (
    "soccer:ranking_overall",
    "soccer:ranking_matches",
    "soccer:ranking_documents",
    "soccer:ranking_interviews",
)


@pytest.fixture
def league():
    return LeagueFactory(tournament=TournamentFactory(), abbrev="SOC", league_type="soccer")


def _url(league, name="soccer:ranking_overall"):
    return reverse(name, kwargs={"slug": league.tournament.slug})


def _login(client, league, role):
    person = UserFactory()
    if role == "host":
        TournamentMembership.objects.create(user=person, tournament=league.tournament, role="host")
    else:
        give_permission(person, league.tournament, role)
    client.force_login(person)
    return person


def test_nothing_is_public(client, league):
    for name in TABS:
        assert client.get(_url(league, name)).status_code != 200


def test_an_archived_tournament_reads_but_refuses_every_save(client, league):
    _login(client, league, "soccer.committee")
    team = TeamFactory(league=league)
    league.tournament.is_archived = True
    league.tournament.archived_at = timezone.now()
    league.tournament.save()
    for name in TABS:
        assert client.get(_url(league, name)).status_code == 200
    posts = (
        ("soccer:ranking_overall", {"action": "save_scores", f"score_{team.pk}_interview": "1"}),
    )
    for name, data in posts:
        assert client.post(_url(league, name), {"league": league.pk, **data}).status_code == 423
    assert not AwardScore.objects.exists()
    assert not RankingSettings.objects.exists()
    assert not league.tournament.award_scoring


def test_a_row_shows_the_parts_the_graph_adds_up(league, places):
    team = TeamFactory(league=league, name="A")
    places({team.pk: 2})
    _scored_document(league, "Poster", {team: 7})
    for criterion, points in (("interview", 3), ("sportsmanship", 2), ("community", 4)):
        AwardScore.objects.create(team=team, criterion=criterion, points=points)
    [row] = ar.award_ranking(league).rows
    assert (row.place, row.gameplay, row.document_points) == (2, 27, Decimal("9.1"))
    assert row.total == Decimal("27") + Decimal("9.1") + 3 + 2 + 4


def test_a_team_without_gameplay_place_or_scored_document_is_incomplete(league):
    team = TeamFactory(league=league, name="A")
    _scored_document(league, "Poster", {})
    [row] = ar.award_ranking(league).rows
    assert row.incomplete == ["no gameplay place", "no scored document"]
    assert row.total == 0 and row.team == team


def test_the_incomplete_pill_shows_on_the_overall_tab(client, league):
    _login(client, league, "soccer.committee")
    TeamFactory(league=league, name="Lonely")
    page = client.get(_url(league)).content.decode()
    assert "incomplete" in page and "Lonely" in page


def test_the_interview_score_is_computed_and_a_hand_entered_score_overrides_it(client, league):
    from interviews.tests.factories import InterviewFactory, interviewer_user, score_by_title

    _login(client, league, "soccer.committee")
    team, _unscored = TeamFactory(league=league, name="A"), TeamFactory(league=league, name="B")
    interview = InterviewFactory(league=league)
    # 11 of 22 rubric points: half of the default interview maximum of 5.
    person = interviewer_user(league.tournament)
    score_by_title(interview, team, person, {"Design": 6, "Code": 5, "Teamwork": 0})

    page = client.get(_url(league)).content.decode()
    assert "computed 2.5" in page and "<strong>2.50</strong>" in page
    assert "no interview score" in page  # B has none

    name = f"score_{team.pk}_interview"
    post = {
        "action": "save_scores",
        "league": league.pk,
        name: "4",
        f"orig_{team.pk}_interview": "",
    }
    client.post(_url(league), post)
    assert "<strong>4</strong>" in client.get(_url(league)).content.decode()

    post.update({name: "", f"orig_{team.pk}_interview": "4"})
    client.post(_url(league), post)
    assert "<strong>2.50</strong>" in client.get(_url(league)).content.decode()


def test_the_interviews_tab_lists_each_teams_result(client, league):
    from interviews.tests.factories import InterviewFactory, interviewer_user, score_by_title

    _login(client, league, "soccer.committee")
    team = TeamFactory(league=league, name="Robo")
    interview = InterviewFactory(league=league)
    person = interviewer_user(league.tournament)
    score_by_title(interview, team, person, {"Design": 6, "Code": 5, "Teamwork": 0})
    page = client.get(_url(league, "soccer:ranking_interviews")).content.decode()
    assert "Robo" in page and "11 <span" in page and "50.00" in page


@pytest.mark.parametrize("role", ["soccer.reviewer", "soccer.interviewer"])
def test_reviewers_and_interviewers_cannot_open_the_interviews_tab(client, league, role):
    _login(client, league, role)
    assert client.get(_url(league, "soccer:ranking_interviews")).status_code == 403


def test_only_the_overall_tab_says_how_the_score_is_made(client, league):
    _login(client, league, "soccer.committee")
    TeamFactory(league=league)
    assert "How the overall score is made" in client.get(_url(league)).content.decode()
    for name in ("soccer:ranking_matches", "soccer:ranking_documents", "soccer:ranking_interviews"):
        assert (
            "How the overall score is made" not in client.get(_url(league, name)).content.decode()
        )
