"""The reviewer-facing "My reviews" page (MyReviewsView), its sidebar
entry; the Rescue overview's Documents tool stays with configurers."""

import re

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.tests.factories import (
    TeamFactory,
    TournamentFactory,
    UserFactory,
    add_member,
    make_rescue_league,
)
from documents.models import Review, ReviewBlock, ReviewQuestion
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
def test_start_continue_view_labels_and_states(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    document = _document(league, questions=5)
    user = _reviewer(league)
    questions = list(ReviewQuestion.objects.filter(review_block__document=document))
    fresh = _hand_in(document, "Fresh")
    started = _hand_in(document, "Started")
    done = _hand_in(document, "Done")
    changed = _hand_in(document, "Changed")
    ReviewFactory(
        submission=started,
        reviewer=user,
        scores={str(q.pk): 2 for q in questions[:2]},
        reviewed_version=started.submitted_version(),
    )
    ReviewFactory(
        submission=done,
        reviewer=user,
        submitted_at=timezone.now(),
        reviewed_version=done.submitted_version(),
    )
    ReviewFactory(
        submission=changed,
        reviewer=user,
        submitted_at=timezone.now(),
        reviewed_version=changed.submitted_version(),
    )
    changed.record_version(at=timezone.now())
    client.force_login(user)

    html = client.get(_my_reviews_url(tournament)).content.decode()

    assert "In progress (2 of 5 scored)" in html
    assert '<span class="pill accent">Changed</span>' in html
    assert "Not started" in html and "Submitted" in html
    rows = {r.team.name: r.url for r in _rows(client, tournament)}
    for name, label in (
        ("Fresh", "Start"),
        ("Started", "Continue"),
        ("Done", "View"),
        ("Changed", "Continue"),
    ):
        assert re.search(rf'href="{rows[name]}"[^>]*>{label}</a>', html), name
    assert fresh.team.name == "Fresh"


def _rows(client, tournament):
    return [r for c in client.get(_my_reviews_url(tournament)).context["cards"] for r in c.rows]


@pytest.mark.sweep
def test_next_to_review_links_to_the_first_unfinished_team(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    document = _document(league)
    user = _reviewer(league)
    first = _hand_in(document, "A")
    _hand_in(document, "B")
    ReviewFactory(
        submission=first,
        reviewer=user,
        submitted_at=timezone.now(),
        reviewed_version=first.submitted_version(),
    )
    client.force_login(user)
    response = client.get(_my_reviews_url(tournament))
    target = next(r.url for r in response.context["cards"][0].rows if r.team.name == "B")
    assert f'href="{target}">Next to review</a>' in response.content.decode()

    Review.objects.create(
        submission=document.submissions.get(team__name="B"),
        reviewer=user,
        submitted_at=timezone.now(),
        reviewed_version=document.submissions.get(team__name="B").submitted_version(),
    )
    assert b"Next to review" not in client.get(_my_reviews_url(tournament)).content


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


def test_the_sidebar_links_my_reviews_to_reviewers_and_the_documents_tool_to_configurers(client):
    tournament = TournamentFactory(is_public=True)
    league = make_rescue_league(tournament)
    landing = reverse("rescue:landing", kwargs={"slug": tournament.slug})
    admin = reverse("documents:hub", kwargs={"slug": tournament.slug})
    mine = _my_reviews_url(tournament).encode()

    client.force_login(_reviewer(league))
    content = client.get(landing).content
    assert b"My reviews" in content and mine in content
    assert not any(f'href="{admin}{end}'.encode() in content for end in ('"', "?")), "no 403 link"

    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    content = client.get(landing).content
    assert b"My reviews" not in content and mine not in content
    assert any(f'href="{admin}{end}'.encode() in content for end in ('"', "?"))
