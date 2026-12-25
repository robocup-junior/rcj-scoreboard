"""The reviewer-facing "My reviews" page (MyReviewsView)."""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import (
    TeamFactory,
    TournamentFactory,
    UserFactory,
    make_rescue_league,
)
from documents.models import ReviewBlock
from documents.tests.factories import (
    DocumentFactory,
    ReviewBlockFactory,
    ReviewerFactory,
    ReviewFactory,
    ReviewQuestionFactory,
    SubmissionFactory,
    assign_reviewer,
)

pytestmark = pytest.mark.django_db


def _my_reviews_url(tournament):
    return reverse("documents:my_reviews", kwargs={"slug": tournament.slug})


def _team_with_document(league, name):
    team = TeamFactory(league=league, name=name)
    document = SubmissionFactory(team=team)
    return team, document


def _reviewer(*leagues):
    user = UserFactory()
    for league in leagues:
        row = ReviewerFactory(user=user, league=league)
        for block in ReviewBlock.objects.filter(document__league=league):
            assign_reviewer(block, row)
    return user


def _document(league, name="Poster", questions=2, **fields):
    """A document of ``league`` with a rubric of ``questions`` questions."""
    document = DocumentFactory(league=league, name=name, **fields)
    block = ReviewBlockFactory(document=document)
    for _ in range(questions):
        ReviewQuestionFactory(review_block=block)
    return document


def _hand_in(document, name, **fields):
    team = TeamFactory(league=document.league, name=name)
    return SubmissionFactory(team=team, document=document, submitted_at=timezone.now(), **fields)


def _cards(response):
    return [
        (card.league.abbrev, card.document.name, [r.team.name for r in card.rows])
        for card in response.context["cards"]
    ]


@pytest.mark.sweep
def test_a_card_per_document_in_the_granted_leagues_with_done_of_total(client):
    tournament = TournamentFactory(is_public=False)
    line = make_rescue_league(tournament, abbrev="RL", order=1)
    maze = make_rescue_league(tournament, abbrev="RM", order=2)
    ungranted = make_rescue_league(tournament, abbrev="RX", order=3)
    poster = _document(line)
    _document(line, name="Safety form")
    _document(maze)
    _document(ungranted)
    _document(maze, name="Off one", requirement="off")
    user = _reviewer(line, maze)
    for i, name in enumerate("ABCD"):
        submission = _hand_in(poster, name)
        if i < 3:
            ReviewFactory(
                submission=submission,
                reviewer=user,
                submitted_at=timezone.now(),
                reviewed_version=submission.submitted_version(),
            )
    _hand_in(maze.documents.get(name="Poster"), "Zed")
    SubmissionFactory(team=TeamFactory(league=line, name="Drafty"), document=poster)
    client.force_login(user)

    response = client.get(_my_reviews_url(tournament))

    assert response.status_code == 200
    assert _cards(response) == [
        ("RL", "Poster", ["A", "B", "C", "D"]),
        ("RL", "Safety form", []),
        ("RM", "Poster", ["Zed"]),
    ]
    html = response.content.decode()
    assert "3 of 4 done" in html and "0 of 1 done" in html
    assert "No team has handed this in yet." in html
    assert "Drafty" not in html, "a team that only has a draft is not listed"


@pytest.mark.sweep
def test_nothing_to_review_says_so_and_a_grant_in_another_tournament_does_not_leak(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    other_league = make_rescue_league(TournamentFactory(is_public=False))
    _team_with_document(other_league, "Elsewhere")

    client.force_login(_reviewer(league))
    response = client.get(_my_reviews_url(tournament))

    assert _cards(response) == []
    assert b"Nothing to review yet" in response.content
    client.force_login(_reviewer(other_league))
    assert client.get(_my_reviews_url(tournament)).status_code == 404
