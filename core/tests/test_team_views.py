"""Tests for Team list / create / update / delete views (#12).

Import views land in a separate file (test_team_import_views.py).
"""

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# TeamListView
# ---------------------------------------------------------------------------


def _list_url(tournament, league):
    return reverse(
        "tournament:team_list",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev},
    )


def test_list_view_public_tournament_visible_to_anon(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    TeamFactory(league=league, name="Visible Team")
    response = client.get(_list_url(t, league))
    assert response.status_code == 200
    assert b"Visible Team" in response.content


def test_list_view_private_tournament_404s_for_anon(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    TeamFactory(league=league)
    response = client.get(_list_url(t, league))
    assert response.status_code == 404


def test_list_view_private_visible_to_member(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=t, role=TournamentMembership.Role.EDITOR)
    client.force_login(user)
    response = client.get(_list_url(t, league))
    assert response.status_code == 200


def test_list_view_hides_mentor_columns_for_anon(client):
    """Anonymous viewers of a public tournament see name/country but
    not mentor_name / members."""
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    TeamFactory(league=league, mentor_name="Parent Name")
    response = client.get(_list_url(t, league))
    assert response.status_code == 200
    assert b"Parent Name" not in response.content


def test_list_view_shows_mentor_columns_for_member(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    TeamFactory(league=league, mentor_name="Parent Name")
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=t, role=TournamentMembership.Role.EDITOR)
    client.force_login(user)
    response = client.get(_list_url(t, league))
    assert response.status_code == 200
    assert b"Parent Name" in response.content


def test_list_view_shows_host_chrome_for_host(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=t, role=TournamentMembership.Role.HOST)
    client.force_login(host)
    response = client.get(_list_url(t, league))
    assert response.status_code == 200
    assert b"New team" in response.content
    assert b"Import CSV" in response.content


def test_list_view_hides_host_chrome_for_editor(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    editor = UserFactory()
    TournamentMembershipFactory(user=editor, tournament=t, role=TournamentMembership.Role.EDITOR)
    client.force_login(editor)
    response = client.get(_list_url(t, league))
    assert response.status_code == 200
    assert b"New team" not in response.content
    assert b"Import CSV" not in response.content


def test_list_view_empty_state_for_host(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=t, role=TournamentMembership.Role.HOST)
    client.force_login(host)
    response = client.get(_list_url(t, league))
    assert response.status_code == 200
    assert b"No teams yet" in response.content


def test_list_view_404s_on_unknown_league_abbrev(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR")
    url = reverse(
        "tournament:team_list",
        kwargs={"slug": t.slug, "abbrev": "BOGUS"},
    )
    response = client.get(url)
    assert response.status_code == 404


def test_list_view_teams_are_alphabetical(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    TeamFactory(league=league, name="Zed")
    TeamFactory(league=league, name="Alpha")
    TeamFactory(league=league, name="Mid")
    response = client.get(_list_url(t, league))
    body = response.content.decode()
    assert body.index("Alpha") < body.index("Mid") < body.index("Zed")


# ---------------------------------------------------------------------------
# TeamCreateView
# ---------------------------------------------------------------------------


def _create_url(tournament, league):
    return reverse(
        "tournament:team_create",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev},
    )


def test_create_view_anon_on_private_404s(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    response = client.get(_create_url(t, league))
    assert response.status_code == 404


def test_create_view_anon_on_public_redirects_to_login(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    response = client.get(_create_url(t, league))
    assert response.status_code == 302
    assert "/accounts/login" in response.url


def test_create_view_editor_gets_403(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    editor = UserFactory()
    TournamentMembershipFactory(user=editor, tournament=t, role=TournamentMembership.Role.EDITOR)
    client.force_login(editor)
    response = client.get(_create_url(t, league))
    assert response.status_code == 403


def test_create_view_host_get_returns_form(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=t, role=TournamentMembership.Role.HOST)
    client.force_login(host)
    response = client.get(_create_url(t, league))
    assert response.status_code == 200
    assert b"name" in response.content.lower()


def test_create_view_host_post_happy_path_creates_team(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=t, role=TournamentMembership.Role.HOST)
    client.force_login(host)
    response = client.post(
        _create_url(t, league),
        data={
            "name": "Robonauts",
            "country": "SK",
            "start_number": "",
            "seed": "",
            "mentor_name": "",
            "mentor_email": "",
            "members": "",
        },
    )
    assert response.status_code == 302
    assert response.url == _list_url(t, league)
    assert league.teams.filter(name="Robonauts").exists()


def test_create_view_duplicate_name_rerenders_with_error(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    TeamFactory(league=league, name="Existing")
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=t, role=TournamentMembership.Role.HOST)
    client.force_login(host)
    response = client.post(
        _create_url(t, league),
        data={
            "name": "Existing",
            "country": "SK",
            "start_number": "",
            "seed": "",
            "mentor_name": "",
            "mentor_email": "",
            "members": "",
        },
    )
    assert response.status_code == 200
    assert league.teams.filter(name="Existing").count() == 1


def test_create_view_duplicate_start_number_rerenders_with_error(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    TeamFactory(league=league, name="First", start_number=7)
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=t, role=TournamentMembership.Role.HOST)
    client.force_login(host)
    response = client.post(
        _create_url(t, league),
        data={
            "name": "Second",
            "country": "SK",
            "start_number": "7",
            "seed": "",
            "mentor_name": "",
            "mentor_email": "",
            "members": "",
        },
    )
    assert response.status_code == 200
    assert not league.teams.filter(name="Second").exists()
