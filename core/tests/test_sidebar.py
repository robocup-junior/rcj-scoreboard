"""The sidebar context processor and the app-shell sidebar / drawer markup."""

from types import SimpleNamespace

import pytest
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory
from django.urls import get_resolver, resolve, reverse

from core.context_processors import _TOURNAMENT_SCOPED_NAMESPACES, nav
from core.tests.factories import (
    LeagueFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db

HOME = reverse("core:home")


def nav_for(user, path=HOME, resolver_match=None):
    request = RequestFactory().get(path)
    request.user = user
    request.resolver_match = resolver_match or resolve(path)
    return nav(request)


def test_anonymous_gets_empty_nav():
    ctx = nav_for(AnonymousUser())
    assert ctx["display_name"] is None
    assert ctx["role_label"] is None
    assert ctx["nav_tournaments"] == []


def test_unscoped_or_unknown_slug_leaves_tournament_keys_empty(public_tournament):
    LeagueFactory(tournament=public_tournament)
    user = UserFactory()
    unknown = nav_for(user, "/t/does-not-exist/")
    foreign = nav_for(
        user,
        resolver_match=SimpleNamespace(
            namespace="articles", kwargs={"slug": public_tournament.slug}
        ),
    )
    for ctx in (unknown, foreign):
        assert ctx["nav_tournament_leagues"] == []
        assert ctx["nav_tournament_team_count"] == 0
    assert foreign["current_tournament_slug"] is None


def test_soccer_pages_are_tournament_scoped(public_tournament):
    path = reverse("soccer:results_entry", kwargs={"slug": public_tournament.slug})
    assert nav_for(UserFactory(), path)["current_tournament_slug"] == public_tournament.slug


def test_every_namespace_mounted_under_t_slug_is_registered():
    mounted = {
        pattern.app_name
        for pattern in get_resolver().url_patterns
        if hasattr(pattern, "url_patterns") and "t/<slug:slug>/" in str(pattern.pattern)
    }
    assert "tournament" in mounted
    assert mounted <= _TOURNAMENT_SCOPED_NAMESPACES


def test_anonymous_shell_has_no_sidebar_or_drawer(client):
    html = client.get(HOME).content.decode()
    for marker in ("nav-toggle", "nav-scrim", 'id="app-sidebar"', "Sign out"):
        assert marker not in html


def test_authenticated_shell_has_drawer_hooks(client):
    client.force_login(UserFactory())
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


TOPBAR_BUTTON = 'class="btn btn-sm btn-outline-primary topbar-enter-results"'


def topbar_html(client, url):
    html = client.get(url).content.decode()
    return html[html.index('<header class="topbar"') : html.index("</header>")]


def test_topbar_enter_results_button_on_pages_extending_base_directly(editor_client, tournament):
    grid_url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
    topbar = topbar_html(editor_client, grid_url)
    assert TOPBAR_BUTTON in topbar
    assert f'href="{grid_url}"' in topbar
