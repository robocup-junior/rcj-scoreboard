"""The sidebar context processor and the app-shell sidebar / drawer markup."""

import pytest
from django.test import Client, RequestFactory
from django.urls import resolve, reverse

from core.tests.factories import (
    LeagueFactory,
    RegionAdminFactory,
    UserFactory,
)
from core.tests.sidebar_helpers import sidebar_html
from core.tests.volunteer_form_helpers import with_profile
from core.web.context_processors import nav
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db

HOME = reverse("core:home")


def nav_for(user, path=HOME, resolver_match=None):
    request = RequestFactory().get(path)
    request.user = user
    request.resolver_match = resolver_match or resolve(path)
    return nav(request)


def dashboard(tournament):
    return reverse("tournament:dashboard", kwargs={"slug": tournament.slug})


def stage_link(name, stage):
    league = stage.league
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": stage.pk}
    return reverse(name, kwargs=kwargs)


def test_the_app_shell_has_a_sidebar_and_drawer_only_when_signed_in(client):
    html = client.get(HOME).content.decode()
    for marker in ("nav-toggle", "nav-scrim", 'id="app-sidebar"', "Sign out"):
        assert marker not in html

    client.force_login(UserFactory(first_name="Marek", last_name="Šuppa", is_superuser=True))
    html = client.get(HOME).content.decode()
    for marker in (
        'class="nav-toggle"',
        'aria-controls="app-sidebar"',
        'id="app-sidebar"',
        'aria-expanded="false"',
        'class="nav-scrim"',
        "js/nav.js",
    ):
        assert marker in html
    start = html.index('<aside class="sidebar"')
    aside = html[start : html.index("</aside>", start)]
    assert "site admin" not in aside, "the name or email address alone"
    assert f'action="{reverse("accounts:logout")}"' in aside
    assert 'method="post"' in aside
    assert "csrfmiddlewaretoken" in aside
    assert "Sign out" in aside

    # A region admin without tournaments gets the create links.
    user = UserFactory()
    RegionAdminFactory(user=user)
    client.force_login(user)
    aside = sidebar_html(client, HOME)
    assert "Your tournaments" in aside
    assert f'href="{reverse("core:tournament_create")}"' in aside
    assert f'href="{reverse("core:catigoal_import")}"' in aside


def _sport_groups(client, url):
    return {group.sport.key: group for group in client.get(url).context["nav_sports"]}


def test_sports_group_the_leagues_follow_the_roles_and_keep_the_users_order(
    host_client, host, tournament
):
    """Sport groups and tools per role, then the dragged order, on one world."""
    LeagueFactory(tournament=tournament, abbrev="SO", order=1)
    LeagueFactory(tournament=tournament, abbrev="RL", order=2, league_type="rescue")
    LeagueFactory(tournament=tournament, abbrev="RM", order=3, league_type="rescue")
    page = host_client.get(dashboard(tournament))
    groups = {group.sport.key: group for group in page.context["nav_sports"]}
    assert [key for key in groups] == ["rescue", "soccer"], "rescue first, no OnStage group"
    assert [league.abbrev for league in groups["rescue"].leagues] == ["RL", "RM"]
    assert [league.abbrev for league in groups["soccer"].leagues] == ["SO"]
    html = page.content.decode()
    aside = html[html.index('<aside class="sidebar"') :]
    assert f'href="{reverse("rescue:landing", kwargs={"slug": tournament.slug})}"' in aside
    assert f'href="{reverse("soccer:landing", kwargs={"slug": tournament.slug})}"' in aside

    # The sport tools follow the caller's roles.
    for staff_role, shown, hidden in [
        (None, {"Ranking", "Documents", "Referees", "Enter results", "People"}, set()),
        ("rescue.committee", {"Ranking", "Documents", "People"}, {"Enter results"}),
    ]:
        user = host
        if staff_role:
            user = UserFactory()
            give_permission(user, tournament, staff_role)
        client = Client()
        client.force_login(user)
        tools = {
            tool.label
            for group in _sport_groups(client, dashboard(tournament)).values()
            for tool in group.tools
        }
        assert shown <= tools, staff_role
        assert not hidden & tools, staff_role

    # A dragged sport order is kept on the user for the next visit.
    assert _post_order(host_client, ["soccer", "rescue"]).status_code == 204
    host_client.logout()
    host_client.force_login(host)
    assert list(_sport_groups(host_client, dashboard(tournament))) == ["soccer", "rescue"]
    # Moving the sports one tournament shows leaves the others in their slots.
    tournament.leagues.filter(abbrev="SO").delete()
    LeagueFactory(tournament=tournament, abbrev="OS", league_type="onstage")
    host.nav_sport_order = []
    host.save()
    _post_order(host_client, ["soccer", "rescue", "onstage"])
    _post_order(host_client, ["onstage", "rescue"])
    assert list(_sport_groups(host_client, dashboard(tournament))) == ["onstage", "rescue"]
    host.refresh_from_db()
    assert host.nav_sport_order == ["soccer", "onstage", "rescue"]
    # A bad order is refused and changes nothing.
    host.nav_sport_order = []
    host.save()
    for keys in (["soccer", "soccer"], ["chess"], "soccer", [1]):
        assert _post_order(host_client, keys).status_code == 400, keys
        host.refresh_from_db()
        assert host.nav_sport_order == [], keys


TOPBAR_BUTTON = 'class="btn btn-sm btn-outline-primary topbar-enter-results"'


def topbar_html(client, url):
    html = client.get(url).content.decode()
    return html[html.index('<header class="topbar"') : html.index("</header>")]


SPORT_ORDER = reverse("core:sport_order")


def _post_order(client, keys):
    return client.post(SPORT_ORDER, {"ordered_ids": keys}, content_type="application/json")


def test_the_sidebar_names_a_person_only_once_they_keep_a_profile():
    user = UserFactory(first_name="Una", last_name="Voss", email="u@example.test")
    assert nav_for(user)["display_name"] == "u@example.test"
    with_profile(user)
    assert nav_for(user)["display_name"] == "Una Voss"
