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


# ---------------------------------------------------------------------------
# LeagueCreateView
# ---------------------------------------------------------------------------


def test_create_view_anon_redirects_to_login(client):
    t = TournamentFactory(is_public=True)
    url = reverse("tournament:league_create", kwargs={"slug": t.slug})
    response = client.get(url)
    assert response.status_code == 302
    assert "/accounts/login/" in response["Location"]


def test_create_view_private_tournament_404s_for_anon(client):
    t = TournamentFactory(is_public=False)
    url = reverse("tournament:league_create", kwargs={"slug": t.slug})
    response = client.get(url)
    assert response.status_code == 404


def test_create_view_editor_is_forbidden(client):
    t = TournamentFactory(is_public=True)
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor,
        tournament=t,
        role=TournamentMembership.Role.EDITOR,
    )
    client.force_login(editor)
    url = reverse("tournament:league_create", kwargs={"slug": t.slug})
    response = client.get(url)
    assert response.status_code == 403


def test_create_view_host_creates_and_redirects(client):
    t = TournamentFactory(is_public=False)
    host = UserFactory()
    TournamentMembershipFactory(
        user=host,
        tournament=t,
        role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse("tournament:league_create", kwargs={"slug": t.slug})
    response = client.post(url, {"name": "Infrared", "abbrev": "ir"})
    assert response.status_code == 302
    detail_url = reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    assert response["Location"] == detail_url
    assert t.leagues.count() == 1
    league = t.leagues.get()
    assert league.name == "Infrared"
    assert league.abbrev == "IR"
    assert league.order == 1


def test_create_view_auto_appends_order(client):
    t = TournamentFactory(is_public=False)
    host = UserFactory()
    TournamentMembershipFactory(
        user=host,
        tournament=t,
        role=TournamentMembership.Role.HOST,
    )
    LeagueFactory(tournament=t, order=1)
    LeagueFactory(tournament=t, order=2)
    client.force_login(host)
    url = reverse("tournament:league_create", kwargs={"slug": t.slug})
    response = client.post(url, {"name": "Third", "abbrev": "THIRD"})
    assert response.status_code == 302
    assert t.leagues.get(abbrev="THIRD").order == 3


def test_create_view_duplicate_abbrev_rerenders_with_error(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host,
        tournament=t,
        role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse("tournament:league_create", kwargs={"slug": t.slug})
    response = client.post(url, {"name": "Infrared v2", "abbrev": "IR"})
    assert response.status_code == 200  # re-render, not redirect
    assert t.leagues.count() == 1


# ---------------------------------------------------------------------------
# LeagueDetailView
# ---------------------------------------------------------------------------


def test_detail_view_public_tournament_is_visible_to_anon(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR", name="Infrared")
    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 200
    assert b"Infrared" in response.content


def test_detail_view_private_tournament_404s_for_anon(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR")
    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 404


def test_detail_view_unknown_abbrev_404s(client):
    t = TournamentFactory(is_public=True)
    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": "NOPE"},
    )
    response = client.get(url)
    assert response.status_code == 404


def test_detail_view_lowercase_abbrev_resolves_same_league(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR", name="Infrared")
    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": "ir"},
    )
    response = client.get(url)
    assert response.status_code == 200
    assert b"Infrared" in response.content


def test_detail_view_shows_stages_in_order(client):
    from core.tests.factories import StageFactory

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    StageFactory(league=league, name="Finals", order=2)
    StageFactory(league=league, name="Groups", order=1)
    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 200
    body = response.content.decode()
    assert body.index("Groups") < body.index("Finals")


# ---------------------------------------------------------------------------
# LeagueUpdateView
# ---------------------------------------------------------------------------


def test_update_view_anon_redirects_to_login(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR")
    url = reverse(
        "tournament:league_edit",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 302


def test_update_view_editor_is_forbidden(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR")
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor,
        tournament=t,
        role=TournamentMembership.Role.EDITOR,
    )
    client.force_login(editor)
    url = reverse(
        "tournament:league_edit",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 403


def test_update_view_host_renames_and_redirects(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR", name="Infrared")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host,
        tournament=t,
        role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse(
        "tournament:league_edit",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(url, {"name": "Infrared (renamed)", "abbrev": "IRR"})
    assert response.status_code == 302
    league.refresh_from_db()
    assert league.name == "Infrared (renamed)"
    assert league.abbrev == "IRR"


def test_update_view_rejects_duplicate_abbrev(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR")
    LeagueFactory(tournament=t, abbrev="VIS")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host,
        tournament=t,
        role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse(
        "tournament:league_edit",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(url, {"name": "Renamed", "abbrev": "VIS"})
    assert response.status_code == 200  # re-render


# ---------------------------------------------------------------------------
# LeagueDeleteView
# ---------------------------------------------------------------------------


def test_delete_view_anon_redirects_to_login(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR")
    url = reverse(
        "tournament:league_delete",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 302


def test_delete_view_editor_is_forbidden(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR")
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor,
        tournament=t,
        role=TournamentMembership.Role.EDITOR,
    )
    client.force_login(editor)
    url = reverse(
        "tournament:league_delete",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 403


def test_delete_view_host_gets_confirmation_page(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR", name="Infrared")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host,
        tournament=t,
        role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse(
        "tournament:league_delete",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 200
    assert b"confirm_abbrev" in response.content


def test_delete_view_empty_league_deletes_on_matching_confirm(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host,
        tournament=t,
        role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse(
        "tournament:league_delete",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(url, {"confirm_abbrev": "IR"})
    assert response.status_code == 302
    assert response["Location"] == reverse(
        "tournament:league_list",
        kwargs={"slug": t.slug},
    )
    assert t.leagues.count() == 0


def test_delete_view_mismatched_confirm_rerenders(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host,
        tournament=t,
        role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse(
        "tournament:league_delete",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(url, {"confirm_abbrev": "WRONG"})
    assert response.status_code == 200
    assert t.leagues.count() == 1


def test_delete_view_league_with_teams_is_refused_even_on_matching_confirm(client):
    from core.tests.factories import TeamFactory

    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    TeamFactory(league=league)  # one team, no StageEntry
    host = UserFactory()
    TournamentMembershipFactory(
        user=host,
        tournament=t,
        role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse(
        "tournament:league_delete",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(url, {"confirm_abbrev": "IR"})
    assert response.status_code == 200  # re-render, not redirect
    assert t.leagues.count() == 1
    # Error message references teams.
    assert b"team" in response.content.lower()


def test_delete_view_rejects_http_delete_method(client):
    """DELETE /t/<slug>/leagues/<abbrev>/delete/ must not bypass the
    typed-abbrev confirmation. http_method_names strips 'delete'."""
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host,
        tournament=t,
        role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse(
        "tournament:league_delete",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.delete(url)
    assert response.status_code == 405
    assert t.leagues.count() == 1


def test_delete_view_pre_check_runs_under_lock_and_blocks_teams_race(client):
    """The teams pre-check runs inside transaction.atomic() with a
    select_for_update on the league row. A concurrent INSERT on
    Team.league that races against this delete serialises against the
    lock, so the re-check under the lock sees the team and refuses;
    the team is not cascade-deleted silently.

    We can't easily construct a real concurrent INSERT in a single-
    threaded test, but we can assert the post-condition that matters:
    after the delete refusal, the league AND the team are both still
    present. The atomicity property is that these two facts hold
    together (either both deleted or neither deleted), never a state
    where the league is gone but the team was silently cascade-
    deleted.
    """
    from core.tests.factories import TeamFactory

    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    team = TeamFactory(league=league)

    host = UserFactory()
    TournamentMembershipFactory(
        user=host,
        tournament=t,
        role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse(
        "tournament:league_delete",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(url, {"confirm_abbrev": "IR"})

    assert response.status_code == 200
    assert t.leagues.filter(pk=league.pk).exists()
    # Team is still there — not silently cascade-deleted.
    assert league.teams.filter(pk=team.pk).exists()
