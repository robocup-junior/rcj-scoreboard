"""The reviewer-facing "My reviews" page (MyReviewsView), its sidebar
entry; the Rescue overview's Documents tool stays with configurers."""

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    TournamentFactory,
    UserFactory,
    add_member,
    make_rescue_league,
)
from documents.models import ReviewBlock
from documents.tests.factories import (
    ReviewerFactory,
    assign_reviewer,
)

pytestmark = pytest.mark.django_db


def _my_reviews_url(tournament):
    return reverse("documents:my_reviews", kwargs={"slug": tournament.slug})


def _reviewer(*leagues):
    user = UserFactory()
    for league in leagues:
        row = ReviewerFactory(user=user, league=league)
        for block in ReviewBlock.objects.filter(document__league=league):
            assign_reviewer(block, row)
    return user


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
