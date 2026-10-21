"""The reviewer-facing "My reviews" page (RescueMyReviewsView), its sidebar
entry, and the Rescue landing's Documents card pointing reviewers at it."""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.tests.factories import TeamFactory, TournamentFactory, UserFactory
from rescue.portal import get_or_create_team_profile
from rescue.tests.factories import (
    RescueDocumentFileFactory,
    RescueDocumentReviewerFactory,
    RescueDocumentReviewFactory,
    RescueReviewAssignmentFactory,
    RescueReviewBlockFactory,
    RescueTeamDocumentFactory,
)
from rescue.tests.test_views import _member, _rescue_league
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db


def _my_reviews_url(tournament):
    return reverse("rescue:my_reviews", kwargs={"slug": tournament.slug})


def _form_url(tournament, league, team):
    return reverse(
        "rescue:document_review_team",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "team_pk": team.pk},
    )


def _team_with_document(league, name):
    team = TeamFactory(league=league, name=name)
    document = RescueTeamDocumentFactory(profile=get_or_create_team_profile(team))
    return team, document


def _reviewer(*leagues):
    user = UserFactory()
    for league in leagues:
        RescueDocumentReviewerFactory(user=user, league=league)
    return user


def _rows(response):
    return [
        (group["league"].abbrev, row["team"].name, row["status"])
        for group in response.context["groups"]
        for row in group["rows"]
    ]


def test_lists_own_reviews_across_granted_leagues(client):
    tournament = TournamentFactory(is_public=False)
    line = _rescue_league(tournament, abbrev="RL", order=1)
    maze = _rescue_league(tournament, abbrev="RM", order=2)
    ungranted = _rescue_league(tournament, abbrev="RX", order=3)
    alpha, alpha_doc = _team_with_document(line, "Alpha")
    _beta, beta_doc = _team_with_document(line, "Beta")
    _team_with_document(maze, "Gamma")
    _team_with_document(ungranted, "Delta")
    user = _reviewer(line, maze)
    RescueDocumentReviewFactory(document=alpha_doc, reviewer=user, submitted_at=timezone.now())
    # Someone else's draft must not read as this reviewer's progress.
    RescueDocumentReviewFactory(document=beta_doc, reviewer=UserFactory())
    client.force_login(user)

    response = client.get(_my_reviews_url(tournament))

    assert response.status_code == 200
    assert _rows(response) == [
        ("RL", "Alpha", "submitted"),
        ("RL", "Beta", "not_started"),
        ("RM", "Gamma", "not_started"),
    ]
    assert _form_url(tournament, line, alpha).encode() in response.content


def test_draft_review_shows_as_draft(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    _team, document = _team_with_document(league, "Alpha")
    user = _reviewer(league)
    RescueDocumentReviewFactory(document=document, reviewer=user)
    client.force_login(user)

    assert _rows(client.get(_my_reviews_url(tournament))) == [("RSC", "Alpha", "draft")]


def test_file_only_submission_is_not_shown_as_missing(client, settings, tmp_path):
    """File questions are stored as ``RescueDocumentFile`` rows, not in
    ``answers``: an upload-only submission still counts, on this page and on
    the per-league queue it links to."""
    settings.MEDIA_ROOT = tmp_path
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    _team, document = _team_with_document(league, "Alpha")
    RescueDocumentFileFactory(document=document)
    client.force_login(_reviewer(league))
    queue_url = reverse(
        "rescue:document_review_queue", kwargs={"slug": tournament.slug, "abbrev": league.abbrev}
    )

    for url in (_my_reviews_url(tournament), queue_url):
        response = client.get(url)
        assert b"Has answers" in response.content, url
        assert b"No submission" not in response.content, url


def test_team_scoped_assignment_limits_rows_to_assigned_teams(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    alpha, _doc = _team_with_document(league, "Alpha")
    _team_with_document(league, "Beta")
    user = _reviewer(league)
    block = RescueReviewBlockFactory(league=league)
    reviewer = user.rescue_document_reviewer_grants.get()
    RescueReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=alpha)
    client.force_login(user)

    assert _rows(client.get(_my_reviews_url(tournament))) == [("RSC", "Alpha", "not_started")]


def test_all_teams_assignment_lists_every_team(client):
    """An "all teams" assignment (``team=None``) next to a team-scoped one
    still covers every team in the league."""
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    alpha, _doc = _team_with_document(league, "Alpha")
    _team_with_document(league, "Beta")
    user = _reviewer(league)
    reviewer = user.rescue_document_reviewer_grants.get()
    RescueReviewAssignmentFactory(
        review_block=RescueReviewBlockFactory(league=league), reviewer=reviewer, team=alpha
    )
    RescueReviewAssignmentFactory(
        review_block=RescueReviewBlockFactory(league=league), reviewer=reviewer, team=None
    )
    client.force_login(user)

    assert _rows(client.get(_my_reviews_url(tournament))) == [
        ("RSC", "Alpha", "not_started"),
        ("RSC", "Beta", "not_started"),
    ]


def test_unassigned_reviewer_sees_no_rows_and_no_host_only_link(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    _team_with_document(league, "Alpha")
    block = RescueReviewBlockFactory(league=league)
    RescueReviewAssignmentFactory(
        review_block=block, reviewer=RescueDocumentReviewerFactory(league=league)
    )
    client.force_login(_reviewer(league))

    response = client.get(_my_reviews_url(tournament))

    assert _rows(response) == []
    assert b"ask a host to assign you" in response.content
    assignments = reverse(
        "rescue:document_review_assignments",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev},
    )
    assert assignments.encode() not in response.content


def test_access_private_tournament(client_for, client, tournament):
    league = _rescue_league(tournament)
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
    other_league = _rescue_league(other)
    _team_with_document(other_league, "Elsewhere")
    client.force_login(_reviewer(other_league))

    assert client.get(_my_reviews_url(tournament)).status_code == 404


def test_sidebar_link_only_for_reviewers(client):
    tournament = TournamentFactory(is_public=True)
    league = _rescue_league(tournament)
    landing = reverse("rescue:landing", kwargs={"slug": tournament.slug})
    assert b"My reviews" not in client.get(landing).content
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    assert b"My reviews" not in client.get(landing).content
    client.force_login(_reviewer(league))
    assert b"My reviews" in client.get(landing).content


def test_landing_documents_card_points_reviewers_at_my_reviews(client):
    tournament = TournamentFactory(is_public=True)
    league = _rescue_league(tournament)
    landing = reverse("rescue:landing", kwargs={"slug": tournament.slug})
    admin = reverse("rescue:document_admin", kwargs={"slug": tournament.slug})
    mine = _my_reviews_url(tournament).encode()

    client.force_login(_reviewer(league))
    content = client.get(landing).content
    assert admin.encode() not in content
    assert content.count(mine) == 2  # sidebar entry + Documents card
    # The card's text matches where it leads: reviewing, not configuring.
    assert b"Review the team documents assigned to you" in content
    assert b"assign reviewers" not in content

    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    content = client.get(landing).content
    assert admin.encode() in content
    assert mine not in content
    assert b"assign reviewers" in content
    assert b"Review the team documents assigned to you" not in content
