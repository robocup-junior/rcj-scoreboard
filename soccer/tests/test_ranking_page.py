"""The Soccer Ranking page: who may open it, the archive lock, the Overall total in points (the
award total of old) and what the Documents tab changes in it."""

from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from documents.tests.scoring_helpers import _scored_document, fit_graph
from interviews.tests.factories import InterviewFactory, interviewer_user, score_by_title
from soccer.models import AwardScore
from soccer.results import award_ranking as ar
from tests.helpers import give_permission

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]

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


@pytest.mark.sweep
def test_the_overall_tab_adds_up_the_graph_flags_incomplete_teams_and_locks_when_archived(
    client, league, places
):
    for name in TABS:
        assert client.get(_url(league, name)).status_code != 200  # nothing is public
    _login(client, league, "soccer.committee")
    team = TeamFactory(league=league, name="A")
    lonely = TeamFactory(league=league, name="Lonely")
    places({team.pk: 2})
    _scored_document(league, "Poster", {team: 7})
    fit_graph(league)
    for criterion, points in (("interview", 3), ("sportsmanship", 2), ("community", 4)):
        AwardScore.objects.create(team=team, criterion=criterion, points=points)
    # A row shows the parts the graph adds up; a team without a place or a scored document is
    # incomplete.
    rows = {row.team.pk: row for row in ar.award_ranking(league).rows}
    row = rows[team.pk]
    assert (row.place, row.gameplay, row.document_points) == (2, 27, Decimal("9.1"))
    assert row.total == Decimal("27") + Decimal("9.1") + 3 + 2 + 4
    assert rows[lonely.pk].incomplete == ["no gameplay place", "no scored document"]
    assert rows[lonely.pk].total == 0
    page = client.get(_url(league)).content.decode()
    assert "incomplete" in page and "Lonely" in page
    # Only the overall tab says how the score is made.
    assert "How the overall score is made" in page
    for name in ("soccer:ranking_matches", "soccer:ranking_documents", "soccer:ranking_interviews"):
        assert (
            "How the overall score is made" not in client.get(_url(league, name)).content.decode()
        )

    # An archived tournament reads but refuses every save.
    league.tournament.is_archived = True
    league.tournament.archived_at = timezone.now()
    league.tournament.save()
    for name in TABS:
        assert client.get(_url(league, name)).status_code == 200
    saved = {"league": league.pk, "action": "save_scores", f"score_{team.pk}_interview": "1"}
    assert client.post(_url(league), saved).status_code == 423
    assert AwardScore.objects.get(team=team, criterion="interview").points == 3


def test_the_interview_score_is_computed_a_hand_entered_score_overrides_it_and_the_tab_lists_it(
    client, league
):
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

    page = client.get(_url(league, "soccer:ranking_interviews")).content.decode()
    assert "A" in page and "11 <span" in page and "50.00" in page
