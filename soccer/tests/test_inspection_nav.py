import pytest
from django.urls import reverse

from core.tests.factories import TournamentMembershipFactory, UserFactory
from soccer.tests.factories import LeagueInspectionProfileFactory

pytestmark = pytest.mark.django_db


def _editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    return user


def _host(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="host")
    return user


def test_dashboard_links_to_modules(client):
    profile = LeagueInspectionProfileFactory()
    league = profile.league
    client.force_login(_editor(league.tournament))
    url = reverse(
        "soccer:inspection_dashboard",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
    resp = client.get(url)
    modules_url = reverse("soccer:inspection_modules", kwargs={"slug": league.tournament.slug})
    assert modules_url.encode() in resp.content


def test_league_detail_links_to_inspection_for_inspectable_league(client):
    profile = LeagueInspectionProfileFactory()
    league = profile.league
    client.force_login(_editor(league.tournament))
    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
    resp = client.get(url)
    dashboard_url = reverse(
        "soccer:inspection_dashboard",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
    assert dashboard_url.encode() in resp.content


def test_league_detail_no_inspection_link_for_non_inspectable_league(client):
    from core.tests.factories import LeagueFactory

    user = UserFactory()
    league = LeagueFactory()
    TournamentMembershipFactory(user=user, tournament=league.tournament, role="editor")
    client.force_login(user)
    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
    resp = client.get(url)
    dashboard_url = reverse(
        "soccer:inspection_dashboard",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
    assert dashboard_url.encode() not in resp.content


def test_league_detail_host_sees_setup_link_when_no_profile(client):
    from core.tests.factories import LeagueFactory

    league = LeagueFactory()  # no inspection profile
    client.force_login(_host(league.tournament))
    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
    resp = client.get(url)
    profile_url = reverse(
        "soccer:inspection_profile",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
    assert profile_url.encode() in resp.content


def test_league_detail_editor_no_setup_link_when_no_profile(client):
    from core.tests.factories import LeagueFactory

    league = LeagueFactory()  # no inspection profile
    client.force_login(_editor(league.tournament))
    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
    resp = client.get(url)
    profile_url = reverse(
        "soccer:inspection_profile",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
    assert profile_url.encode() not in resp.content


def test_dashboard_host_sees_edit_profile_link(client):
    profile = LeagueInspectionProfileFactory()
    league = profile.league
    client.force_login(_host(league.tournament))
    url = reverse(
        "soccer:inspection_dashboard",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
    resp = client.get(url)
    profile_url = reverse(
        "soccer:inspection_profile",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
    assert profile_url.encode() in resp.content


def test_sidebar_shows_inspection_link_for_inspectable_league(client):
    profile = LeagueInspectionProfileFactory()
    league = profile.league
    client.force_login(_editor(league.tournament))
    url = reverse("tournament:dashboard", kwargs={"slug": league.tournament.slug})
    resp = client.get(url)
    dash_url = reverse(
        "soccer:inspection_dashboard",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
    assert dash_url.encode() in resp.content


def test_robot_page_links_to_sibling_robot(client):
    from core.tests.factories import TeamFactory

    profile = LeagueInspectionProfileFactory(robots_per_team=2)
    league = profile.league
    team = TeamFactory(league=league)
    client.force_login(_editor(league.tournament))
    url = reverse(
        "soccer:robot_inspection",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "team_pk": team.pk,
            "number": 1,
        },
    )
    resp = client.get(url)
    sibling_url = reverse(
        "soccer:robot_inspection",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "team_pk": team.pk,
            "number": 2,
        },
    )
    assert sibling_url.encode() in resp.content
    # Only the sibling is linked, not a self-link in the switcher.
    assert b"Robot 2 \xe2\x86\x92" in resp.content
    assert b"Robot 1 \xe2\x86\x92" not in resp.content


def test_sidebar_no_inspection_link_without_profile(client):
    from core.tests.factories import LeagueFactory

    league = LeagueFactory()  # no inspection profile
    client.force_login(_editor(league.tournament))
    url = reverse("tournament:dashboard", kwargs={"slug": league.tournament.slug})
    resp = client.get(url)
    dash_url = reverse(
        "soccer:inspection_dashboard",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
    assert dash_url.encode() not in resp.content
