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
    # With ``league`` pinned on the form instance at construction time,
    # the duplicate must be caught by ``validate_unique`` (surfacing
    # Django's stock "Team with this League and Name already exists"
    # message) rather than the IntegrityError fallback (which emits
    # the generic "name or start_number" catch-all message). The
    # fallback remains as a race-safety net for concurrent inserts.
    form = response.context["form"]
    assert not form.is_valid()
    error_text = " ".join(str(e) for errors in form.errors.values() for e in errors)
    assert "already exists" in error_text
    assert "name or start_number" not in error_text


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


# ---------------------------------------------------------------------------
# TeamUpdateView
# ---------------------------------------------------------------------------


def _edit_url(tournament, league, team):
    return reverse(
        "tournament:team_edit",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "pk": team.pk,
        },
    )


def test_update_view_host_get_returns_form_prefilled(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    team = TeamFactory(league=league, name="Original", country="SK")
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=t, role=TournamentMembership.Role.HOST)
    client.force_login(host)
    response = client.get(_edit_url(t, league, team))
    assert response.status_code == 200
    assert b"Original" in response.content


def test_update_view_editor_gets_403(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    team = TeamFactory(league=league)
    editor = UserFactory()
    TournamentMembershipFactory(user=editor, tournament=t, role=TournamentMembership.Role.EDITOR)
    client.force_login(editor)
    response = client.get(_edit_url(t, league, team))
    assert response.status_code == 403


def test_update_view_host_post_updates_team(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    team = TeamFactory(league=league, name="Original", country="SK")
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=t, role=TournamentMembership.Role.HOST)
    client.force_login(host)
    response = client.post(
        _edit_url(t, league, team),
        data={
            "name": "Renamed",
            "country": "US",
            "start_number": "",
            "seed": "",
            "mentor_name": "",
            "mentor_email": "",
            "members": "",
        },
    )
    assert response.status_code == 302
    team.refresh_from_db()
    assert team.name == "Renamed"
    assert team.country.code == "US"


def test_update_view_clears_optional_fields_with_blank_values(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    team = TeamFactory(
        league=league,
        name="Alice",
        country="SK",
        mentor_name="Old Mentor",
        mentor_email="old@example.test",
        members="Alice Jr; Bob Jr",
    )
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=t, role=TournamentMembership.Role.HOST)
    client.force_login(host)
    response = client.post(
        _edit_url(t, league, team),
        data={
            "name": "Alice",
            "country": "SK",
            "start_number": "",
            "seed": "",
            "mentor_name": "",
            "mentor_email": "",
            "members": "",
        },
    )
    assert response.status_code == 302
    team.refresh_from_db()
    assert team.mentor_name == ""
    assert team.mentor_email == ""
    assert team.members == ""


def test_update_view_pk_from_another_league_404s(client):
    """URL tampering — a pk whose league does not match the URL
    <abbrev> must 404 instead of editing the wrong team."""
    t = TournamentFactory(is_public=True)
    league_a = LeagueFactory(tournament=t, abbrev="AA")
    league_b = LeagueFactory(tournament=t, abbrev="BB")
    team_in_b = TeamFactory(league=league_b)
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=t, role=TournamentMembership.Role.HOST)
    client.force_login(host)
    # Use league_a's abbrev in the URL but team_in_b's pk.
    url = reverse(
        "tournament:team_edit",
        kwargs={"slug": t.slug, "abbrev": league_a.abbrev, "pk": team_in_b.pk},
    )
    response = client.get(url)
    assert response.status_code == 404


def test_update_view_post_collision_rerenders(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    TeamFactory(league=league, name="Taken")
    team = TeamFactory(league=league, name="Mine")
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=t, role=TournamentMembership.Role.HOST)
    client.force_login(host)
    response = client.post(
        _edit_url(t, league, team),
        data={
            "name": "Taken",
            "country": "SK",
            "start_number": "",
            "seed": "",
            "mentor_name": "",
            "mentor_email": "",
            "members": "",
        },
    )
    assert response.status_code == 200
    team.refresh_from_db()
    assert team.name == "Mine"


# ---------------------------------------------------------------------------
# TeamDeleteView
# ---------------------------------------------------------------------------


def _delete_url(tournament, league, team):
    return reverse(
        "tournament:team_delete",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "pk": team.pk,
        },
    )


def test_delete_view_get_shows_confirmation(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    team = TeamFactory(league=league, name="Goner")
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=t, role=TournamentMembership.Role.HOST)
    client.force_login(host)
    response = client.get(_delete_url(t, league, team))
    assert response.status_code == 200
    assert b"Goner" in response.content


def test_delete_view_editor_gets_403(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    team = TeamFactory(league=league)
    editor = UserFactory()
    TournamentMembershipFactory(user=editor, tournament=t, role=TournamentMembership.Role.EDITOR)
    client.force_login(editor)
    response = client.get(_delete_url(t, league, team))
    assert response.status_code == 403


def test_delete_view_host_post_deletes_team(client):
    from core.models import Team

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    team = TeamFactory(league=league, name="Goner")
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=t, role=TournamentMembership.Role.HOST)
    client.force_login(host)
    response = client.post(_delete_url(t, league, team))
    assert response.status_code == 302
    assert response.url == _list_url(t, league)
    assert not Team.objects.filter(pk=team.pk).exists()


def test_delete_view_blocked_when_team_has_stage_entry(client):
    """PROTECT via StageEntry.team blocks deletion; the view catches
    ProtectedError and re-renders with an error message."""
    from core.models import Team
    from core.tests.factories import StageEntryFactory, StageFactory

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    team = TeamFactory(league=league, name="Rooted")
    stage = StageFactory(league=league)
    StageEntryFactory(stage=stage, team=team)
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=t, role=TournamentMembership.Role.HOST)
    client.force_login(host)
    response = client.post(_delete_url(t, league, team))
    # ProtectedError -> re-render confirmation page with error
    assert response.status_code == 200
    assert Team.objects.filter(pk=team.pk).exists()
    assert b"cannot be deleted" in response.content.lower()


def test_delete_view_http_DELETE_is_rejected(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    team = TeamFactory(league=league)
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=t, role=TournamentMembership.Role.HOST)
    client.force_login(host)
    response = client.delete(_delete_url(t, league, team))
    assert response.status_code == 405


def test_delete_view_pk_from_another_league_404s(client):
    t = TournamentFactory(is_public=True)
    league_a = LeagueFactory(tournament=t, abbrev="AA")
    league_b = LeagueFactory(tournament=t, abbrev="BB")
    team_in_b = TeamFactory(league=league_b)
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=t, role=TournamentMembership.Role.HOST)
    client.force_login(host)
    url = reverse(
        "tournament:team_delete",
        kwargs={"slug": t.slug, "abbrev": league_a.abbrev, "pk": team_in_b.pk},
    )
    response = client.get(url)
    assert response.status_code == 404
