"""Tests for League list / detail / create / update / delete views (#11)."""

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# LeagueListView
# ---------------------------------------------------------------------------


def test_list_view_public_tournament_is_visible_to_anon(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR", name="Infrared")
    url = reverse("tournament:league_list", kwargs={"slug": t.slug})
    response = client.get(url)
    assert response.status_code == 200
    assert b"Infrared" in response.content


def test_list_view_private_tournament_404s_for_anon(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t)
    url = reverse("tournament:league_list", kwargs={"slug": t.slug})
    response = client.get(url)
    assert response.status_code == 404


def test_list_view_private_tournament_visible_to_member(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR")
    user = UserFactory()
    TournamentMembershipFactory(
        user=user,
        tournament=t,
        role=TournamentMembership.Role.EDITOR,
    )
    client.force_login(user)
    url = reverse("tournament:league_list", kwargs={"slug": t.slug})
    response = client.get(url)
    assert response.status_code == 200


def test_list_view_hides_chrome_for_read_only_user(client):
    """Non-host readers should not see the 'New league' or Edit/Delete
    buttons. Exact-string check is fragile; use a sentinel."""
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t)
    url = reverse("tournament:league_list", kwargs={"slug": t.slug})
    response = client.get(url)
    assert response.status_code == 200
    assert b"New league" not in response.content


def test_list_view_shows_chrome_for_host(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t)
    host = UserFactory()
    TournamentMembershipFactory(
        user=host,
        tournament=t,
        role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse("tournament:league_list", kwargs={"slug": t.slug})
    response = client.get(url)
    assert response.status_code == 200
    assert b"New league" in response.content


def test_list_view_orders_leagues_by_order_field(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="Z", name="Zed", order=3)
    LeagueFactory(tournament=t, abbrev="A", name="Alpha", order=1)
    LeagueFactory(tournament=t, abbrev="M", name="Mid", order=2)
    url = reverse("tournament:league_list", kwargs={"slug": t.slug})
    response = client.get(url)
    body = response.content.decode()
    assert body.index("Alpha") < body.index("Mid") < body.index("Zed")
