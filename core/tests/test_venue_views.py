"""Tests for Venue + VenueAvailability CRUD views (#13)."""

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
    VenueFactory,
)

pytestmark = pytest.mark.django_db


def _list_url(t, league):
    return reverse(
        "tournament:venue_list",
        kwargs={"slug": t.slug, "abbrev": league.abbrev},
    )


def _detail_url(t, league, venue):
    return reverse(
        "tournament:venue_detail",
        kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": venue.pk},
    )


def _make_pinned_venue(league, **kwargs):
    """Create a venue and pin it to ``league`` via the M2M — the per-
    league views only see venues whose M2M includes the URL league."""
    venue = VenueFactory(tournament=league.tournament, **kwargs)
    venue.leagues.set([league])
    return venue


# ---------------------------------------------------------------------------
# VenueListView — read visibility
# ---------------------------------------------------------------------------


def test_list_view_public_tournament_visible_to_anon(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    _make_pinned_venue(league, name="Field 01")
    response = client.get(_list_url(t, league))
    assert response.status_code == 200
    assert b"Field 01" in response.content


def test_list_view_private_tournament_404s_for_anon(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    _make_pinned_venue(league)
    response = client.get(_list_url(t, league))
    assert response.status_code == 404


def test_list_view_editor_sees_list(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=t, role=TournamentMembership.Role.EDITOR)
    client.force_login(user)
    response = client.get(_list_url(t, league))
    assert response.status_code == 200


def test_list_view_hides_universal_and_other_league_venues(client):
    """Per Q4/Q3a: the per-league list only shows venues whose M2M
    includes this league. Universal venues (empty M2M) and other-
    league venues are invisible here."""
    t = TournamentFactory(is_public=True)
    ir = LeagueFactory(tournament=t, abbrev="IR")
    vis = LeagueFactory(tournament=t, abbrev="VIS")
    _make_pinned_venue(ir, name="IR Field")
    VenueFactory(tournament=t, name="Universal")
    _make_pinned_venue(vis, name="VIS Field")
    response = client.get(_list_url(t, ir))
    assert response.status_code == 200
    assert b"IR Field" in response.content
    assert b"Universal" not in response.content
    assert b"VIS Field" not in response.content


# ---------------------------------------------------------------------------
# VenueDetailView — basic render + cross-league tampering
# ---------------------------------------------------------------------------


def test_detail_view_renders_venue(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league, name="Field 07")
    response = client.get(_detail_url(t, league, venue))
    assert response.status_code == 200
    assert b"Field 07" in response.content


def test_detail_view_cross_league_tampering_404s(client):
    """A venue pinned to VIS is invisible under an IR URL."""
    t = TournamentFactory(is_public=True)
    ir = LeagueFactory(tournament=t, abbrev="IR")
    vis = LeagueFactory(tournament=t, abbrev="VIS")
    venue = _make_pinned_venue(vis)
    response = client.get(_detail_url(t, ir, venue))
    assert response.status_code == 404
