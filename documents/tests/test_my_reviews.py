"""The reviewer-facing "My reviews" page (MyReviewsView), its sidebar
entry; the Rescue overview's Documents tool stays with configurers."""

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
from documents.tests.factories import (
    DocumentFactory,
    ReviewerFactory,
    SubmissionFactory,
    SubmissionFileFactory,
    first_document_pk,
)
from tests.helpers import assert_access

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
        ReviewerFactory(user=user, league=league)
    return user


def _docs(response):
    return [
        (group["league"].abbrev, [c.name for c in group["documents"]])
        for group in response.context["groups"]
    ]


def test_lists_each_granted_leagues_documents_linking_to_their_queues(client):
    tournament = TournamentFactory(is_public=False)
    line = make_rescue_league(tournament, abbrev="RL", order=1)
    maze = make_rescue_league(tournament, abbrev="RM", order=2)
    ungranted = make_rescue_league(tournament, abbrev="RX", order=3)
    poster = DocumentFactory(league=line, name="Poster")
    DocumentFactory(league=line, name="Safety form")
    DocumentFactory(league=maze, name="Poster")
    DocumentFactory(league=ungranted, name="Poster")
    DocumentFactory(league=maze, name="Off one", requirement="off")
    client.force_login(_reviewer(line, maze))

    response = client.get(_my_reviews_url(tournament))

    assert response.status_code == 200
    assert _docs(response) == [("RL", ["Poster", "Safety form"]), ("RM", ["Poster"])]
    queue = reverse(
        "documents:review_queue",
        kwargs={"slug": tournament.slug, "abbrev": "RL", "pk": poster.pk},
    )
    assert queue.encode() in response.content


def test_a_league_without_documents_says_so(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    client.force_login(_reviewer(league))

    response = client.get(_my_reviews_url(tournament))

    assert _docs(response) == [("RSC", [])]
    assert b"No documents are on in this league." in response.content


def test_the_queue_lists_submitted_teams_and_not_drafts(client, settings, tmp_path):
    """File questions are stored as ``SubmissionFile`` rows, not in ``answers``: an upload-only
    submission still counts on the per-document queue. A team that only has a draft does not."""
    settings.MEDIA_ROOT = tmp_path
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    _team, document = _team_with_document(league, "Alpha")
    SubmissionFileFactory(submission=document)
    document.submitted_at = timezone.now()
    document.save()
    document.record_version()
    _team_with_document(league, "Drafty")  # a draft: never submitted
    client.force_login(_reviewer(league))
    queue_url = reverse(
        "documents:review_queue",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "pk": first_document_pk(league),
        },
    )

    response = client.get(queue_url)
    assert b"Alpha" in response.content
    assert b"Drafty" not in response.content


def test_access_private_tournament(client_for, client, tournament):
    league = make_rescue_league(tournament)
    url = _my_reviews_url(tournament)
    # Hosts and scorers without a review grant have nothing to list: same 404 as My matches.
    assert_access(client_for, url, anon=404, viewer=404, scorer=404, host=404)
    client.force_login(_reviewer(league))
    assert client.get(url).status_code == 200


def test_access_public_tournament(client_for, public_tournament):
    assert_access(client_for, _my_reviews_url(public_tournament), anon="login", viewer=404)


def test_grant_in_another_tournament_does_not_leak(client):
    tournament = TournamentFactory(is_public=False)
    other = TournamentFactory(is_public=False)
    other_league = make_rescue_league(other)
    _team_with_document(other_league, "Elsewhere")
    client.force_login(_reviewer(other_league))

    assert client.get(_my_reviews_url(tournament)).status_code == 404


def test_sidebar_link_only_for_reviewers(client):
    tournament = TournamentFactory(is_public=True)
    league = make_rescue_league(tournament)
    landing = reverse("rescue:landing", kwargs={"slug": tournament.slug})
    assert b"My reviews" not in client.get(landing).content
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    assert b"My reviews" not in client.get(landing).content
    client.force_login(_reviewer(league))
    assert b"My reviews" in client.get(landing).content


def test_the_documents_tool_is_for_configurers_and_reviewers_use_my_reviews(client):
    tournament = TournamentFactory(is_public=True)
    league = make_rescue_league(tournament)
    landing = reverse("rescue:landing", kwargs={"slug": tournament.slug})
    admin = reverse("documents:hub", kwargs={"slug": tournament.slug})
    mine = _my_reviews_url(tournament).encode()

    client.force_login(_reviewer(league))
    content = client.get(landing).content
    assert not any(f'href="{admin}{end}'.encode() in content for end in ('"', "?")), "no 403 link"
    assert mine in content

    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    content = client.get(landing).content
    assert any(f'href="{admin}{end}'.encode() in content for end in ('"', "?"))
    assert mine not in content
