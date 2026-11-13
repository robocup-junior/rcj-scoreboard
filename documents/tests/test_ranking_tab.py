"""The Ranking tab: a league's interim document totals, read-only."""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import LeagueFactory, TeamFactory, add_staff
from documents.tests.factories import (
    DocumentFactory,
    ReviewAssignmentFactory,
    ReviewBlockFactory,
    ReviewerFactory,
    ReviewFactory,
    ReviewQuestionFactory,
    SubmissionFactory,
)

pytestmark = pytest.mark.django_db


def _url(tournament, **query):
    url = reverse("documents:ranking", kwargs={"slug": tournament.slug})
    return url + ("?" + "&".join(f"{k}={v}" for k, v in query.items()) if query else "")


def _document(league, name, weight, ratings, *, counts=True):
    """An absolute-score document with one 0-10 question; ``ratings`` is ``{team: rating}``."""
    document = DocumentFactory(
        league=league,
        name=name,
        requirement="required",
        counts_toward_ranking=counts,
        ranking_weight=weight,
        score_mode="absolute",
    )
    block = ReviewBlockFactory(league=league, document=document, weight=1)
    question = ReviewQuestionFactory(review_block=block, scale_least=0, scale_most=10)
    reviewer = ReviewerFactory(league=league)
    ReviewAssignmentFactory(review_block=block, reviewer=reviewer)
    for team, rating in ratings.items():
        ReviewFactory(
            submission=SubmissionFactory(team=team, document=document, submitted_at=timezone.now()),
            reviewer=reviewer.user,
            scores={str(question.id): rating},
            submitted_at=timezone.now(),
        )
    return document


@pytest.fixture
def teams(league):
    return TeamFactory(league=league, name="Alpha"), TeamFactory(league=league, name="Beta")


def test_ranking_rows_sorted_by_total(host, tournament, league, teams, client):
    alpha, beta = teams
    _document(league, "Poster", 50, {beta: 4, alpha: 8})
    _document(league, "TDP", 50, {beta: 4, alpha: 6})
    html = client.get(_url(tournament)).content.decode()
    assert html.index("Beta") > html.index("Alpha")
    assert "<strong>70.00%</strong>" in html and "<strong>40.00%</strong>" in html
    assert "80.00%" in html and "60.00%" in html
    rows = client.get(_url(tournament)).context["cards"][0]["rows"]
    assert [r["team"].name for r in rows] == ["Alpha", "Beta"]


def test_review_only_documents_have_no_column(host, tournament, league, teams, client):
    alpha, _beta = teams
    _document(league, "Poster", None, {alpha: 8})
    _document(league, "Notes", None, {alpha: 5}, counts=False)
    html = client.get(_url(tournament)).content.decode()
    assert ">Poster</th>" in html and ">Notes</th>" not in html


def test_no_weight_column(host, tournament, league, teams, client):
    _document(league, "Poster", None, {teams[0]: 8})
    html = client.get(_url(tournament)).content.decode()
    table = html[html.index("<thead>") : html.index("</thead>")]
    assert "Weight" not in table


def test_team_without_reviews_shows_zero_not_reviewed(host, tournament, league, teams, client):
    alpha, _beta = teams
    _document(league, "Poster", None, {alpha: 8})
    html = client.get(_url(tournament)).content.decode()
    beta_row = html[html.index("Beta") : html.index("</tr>", html.index("Beta"))]
    assert "0.00%" in beta_row and "not reviewed" in beta_row
    alpha_row = html[html.index("Alpha") : html.index("</tr>", html.index("Alpha"))]
    assert "not reviewed" not in alpha_row


def test_league_without_counting_document_message(host, tournament, league, teams, client):
    _document(league, "Notes", None, {}, counts=False)
    html = client.get(_url(tournament)).content.decode()
    assert "No document counts toward the ranking in:" in html and league.abbrev in html


def test_ranking_with_bad_weights_shows_problem(host, tournament, league, teams, client):
    alpha, _beta = teams
    _document(league, "Poster", 40, {alpha: 10})
    _document(league, "TDP", 30, {alpha: 10})
    response = client.get(_url(tournament))
    assert response.status_code == 200
    assert "Weights add up to 70%, must be 100%." in response.content.decode()
    assert "70.00%" in response.content.decode()


def test_ranking_filter_league_and_team_saved(host, tournament, league, client):
    other = LeagueFactory(tournament=tournament, abbrev="OTH", league_type="soccer")
    alpha = TeamFactory(league=league, name="Alpha")
    TeamFactory(league=league, name="Beta")
    gamma = TeamFactory(league=other, name="Gamma")
    _document(league, "Poster", None, {alpha: 8})
    _document(other, "Poster", None, {gamma: 8})
    html = client.get(_url(tournament, league=league.pk, q="alp")).content.decode()
    assert "Alpha" in html and "Beta" not in html and "Gamma" not in html
    page = client.get(_url(tournament))  # a bare visit restores the saved filter
    assert "Showing your saved filter" in page.content.decode()
    assert [c["league"] for c in page.context["cards"]] == [league]
    assert [r["team"].name for r in page.context["cards"][0]["rows"]] == ["Alpha"]


def test_committee_sees_only_own_sport_cards(client, tournament, league):
    rescue = LeagueFactory(tournament=tournament, abbrev="RSC", league_type="rescue")
    soccer_team = TeamFactory(league=league, name="Kickers")
    rescue_team = TeamFactory(league=rescue, name="Rescuers")
    _document(league, "Poster", None, {soccer_team: 8})
    _document(rescue, "Poster", None, {rescue_team: 8})
    client.force_login(add_staff(tournament, "rescue.committee"))
    html = client.get(_url(tournament)).content.decode()
    assert "Rescuers" in html and "Kickers" not in html
