"""The sidebar context processor and the app-shell sidebar / drawer markup."""

import re
from types import SimpleNamespace

import pytest
from django.test import Client, RequestFactory
from django.urls import get_resolver, resolve, reverse

from core.models import League
from core.people.service import give_role, referee_role
from core.roles import Cap
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RegionAdminFactory,
    StageFactory,
    TeamFactory,
    TournamentMembershipFactory,
    UserFactory,
    make_applicant,
)
from core.tests.sidebar_helpers import sidebar_html
from core.web.context_processors import _TOURNAMENT_SCOPED_NAMESPACES, nav
from tests.helpers import get_home, give_permission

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


@pytest.mark.sweep
def test_the_nav_context_names_the_caller_scopes_the_tournament_and_gates_results_entry(
    public_tournament,
):
    """The context processor: display name, role label, tournament scope and results entry for
    many callers. Pure function calls, no page loads."""
    t = public_tournament
    user = UserFactory(email="u@example.test", first_name="", last_name="")
    assert nav_for(user)["display_name"] == "u@example.test"

    # The tournament role label outranks the account label.
    for is_superuser, is_region_admin, membership, staff_role, label in [
        (False, False, "host", None, "host"),
        (False, False, None, "rescue.judge", "Rescue judge"),
        (True, False, "host", None, "host"),
        (True, False, None, None, "site admin"),
        (False, True, None, None, "region admin"),
        (False, False, None, None, None),
    ]:
        user = UserFactory(is_superuser=is_superuser)
        if is_region_admin:
            RegionAdminFactory(user=user)
        if membership:
            TournamentMembershipFactory(user=user, tournament=t, role=membership)
        if staff_role:
            give_permission(user, t, staff_role)
        assert nav_for(user, dashboard(t))["role_label"] == label, (membership, staff_role)

    # W-25: the banner says referee, so the chip must not say only the staff role.
    from soccer.tests.factories import RefereeFactory

    user = UserFactory()
    referee = RefereeFactory(tournament=t, person__user=user)
    assert nav_for(user, dashboard(t)).get("role_label") == "Referee"
    give_permission(user, t, "soccer.inspector")
    # The staff role by its name here (core.people.role_tokens.role_names).
    assert nav_for(user, dashboard(t))["role_label"] == "Referee, Soccer: Robot inspector"
    # The referee role says referee itself: never twice.
    give_role(referee.person, referee_role(t))
    assert nav_for(user, dashboard(t))["role_label"] == "Referee, Soccer: Robot inspector"

    # An unscoped or unknown slug leaves the tournament keys empty; soccer pages are scoped.
    LeagueFactory(tournament=t)
    user = UserFactory()
    unknown = nav_for(user, "/t/does-not-exist/")
    foreign = nav_for(
        user, resolver_match=SimpleNamespace(namespace="articles", kwargs={"slug": t.slug})
    )
    for ctx in (unknown, foreign):
        assert ctx["nav_tournament_leagues"] == []
        assert ctx["nav_tournament_team_count"] == 0
    assert foreign["current_tournament_slug"] is None
    path = reverse("soccer:results_entry", kwargs={"slug": t.slug})
    assert nav_for(UserFactory(), path)["current_tournament_slug"] == t.slug

    # Who may enter results.
    for role, expected in [
        ("host", True),
        ("scorer", True),
        ("superuser", True),
        ("region_admin", True),
        ("other_region_admin", False),
        ("viewer", False),
    ]:
        user = UserFactory(is_superuser=role == "superuser")
        if role == "host":
            TournamentMembershipFactory(user=user, tournament=t, role=role)
        elif role == "scorer":
            for staff_role in ("rescue.judge", "soccer.committee"):
                give_permission(user, t, staff_role)
        elif role == "region_admin":
            RegionAdminFactory(user=user, region=t.region)
        elif role == "other_region_admin":
            RegionAdminFactory(user=user)
        ctx = nav_for(user, dashboard(t))
        assert (Cap.RESULTS_ENTER in ctx["nav_soccer_caps"]) is expected, role


@pytest.mark.sweep
def test_every_namespace_mounted_under_t_slug_is_registered():
    mounted = {
        pattern.app_name
        for pattern in get_resolver().url_patterns
        if hasattr(pattern, "url_patterns") and "t/<slug:slug>/" in str(pattern.pattern)
    }
    assert "tournament" in mounted
    assert mounted <= _TOURNAMENT_SCOPED_NAMESPACES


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
    assert "Marek Šuppa · site admin" in aside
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


@pytest.mark.sweep
def test_the_tournament_sidebar_for_a_host_highlights_the_current_page(
    client, tournament, league, stage
):
    TeamFactory.create_batch(3, league=league)
    other = LeagueFactory(tournament=tournament, abbrev="LW")
    StageFactory(league=other, stage_type="round_robin")
    user = UserFactory(first_name="Ada", last_name="Lovelace")
    TournamentMembershipFactory(user=user, tournament=tournament, role="host")
    client.force_login(user)
    aside = sidebar_html(client, dashboard(tournament))
    slug = {"slug": tournament.slug}
    assert f'href="{HOME}"' in aside
    assert f'<div class="side-section">{tournament.name}</div>' in aside
    assert f'href="{reverse("tournament:league_list", kwargs=slug)}"' not in aside
    assert '<span class="count">3</span>' in aside  # teams
    _, tournament_links = aside.split('id="nav-quick"', 1)
    quick, rest = tournament_links.split('id="nav-leagues"', 1)
    tree, setup = rest.split('id="nav-setup"', 1)
    assert reverse("soccer:results_entry", kwargs=slug) in quick
    assert reverse("tournament:referee_list", kwargs=slug) in setup
    assert reverse("tournament:mail_outgoing", kwargs=slug) in quick
    assert reverse("tournament:calendar", kwargs=slug) in quick
    assert reverse("soccer:dashboard_jump_to_match", kwargs=slug) not in aside
    detail = reverse("tournament:league_detail", kwargs={**slug, "abbrev": league.abbrev})
    assert detail in tree
    assert "IR · Infrared" in aside
    assert stage_link("soccer:stage_progress", stage) in aside
    assert 'class="side-item nested-2"' in aside
    assert "Ada Lovelace · host" in aside
    assert reverse("soccer:schedule", kwargs=slug) in aside
    assert "Publish" not in aside

    # The league page: its stages start open and the others folded (the URL's case is free),
    # and only the nested league item is active.
    for abbrev in ("IR", "ir"):
        url = reverse("tournament:league_detail", kwargs={**slug, "abbrev": abbrev})
        response = client.get(url)
        html = response.content.decode()
        start = html.index('<aside class="sidebar"')
        aside = html[start : html.index("</aside>", start)]
        assert f'id="nav-league-{league.pk}">' in aside, abbrev
        assert f'id="nav-league-{other.pk}" hidden>' in aside, abbrev
        assert {g.sport.key: g for g in response.context["nav_sports"]}["soccer"].current, abbrev
        if abbrev == "IR":
            assert len(re.findall(r'class="side-item[^"]* active"', aside)) == 1
            assert re.search(rf'side-item nested active"\s+href="{detail}"', aside)
    # The standings page: only the nested stage link.
    aside = sidebar_html(client, stage_link("soccer:stage_standings", stage))
    assert len(re.findall(r'class="side-item[^"]* active"', aside)) == 1
    progress = stage_link("soccer:stage_progress", stage)
    assert re.search(rf'side-item nested-2 active"\s+href="{progress}"', aside)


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


@pytest.mark.sweep
def test_the_topbar_enter_results_button_follows_the_role(client_for, public_tournament):
    slug = {"slug": public_tournament.slug}
    grid_url = reverse("soccer:results_entry", kwargs=slug)
    for role, shown in [("host", True), ("viewer", False), ("anon", False)]:
        topbar = topbar_html(client_for(role), reverse("tournament:dashboard", kwargs=slug))
        assert (TOPBAR_BUTTON in topbar) is shown, role
        assert (f'href="{grid_url}"' in topbar) is shown, role
    # A scorer, also on pages extending the base template directly.
    topbar = topbar_html(client_for("scorer"), grid_url)
    assert TOPBAR_BUTTON in topbar
    assert f'href="{grid_url}"' in topbar
    # Not without a tournament.
    html = get_home(client_for("host")).content.decode()
    assert TOPBAR_BUTTON not in html[html.index('<header class="topbar"') : html.index("</header>")]


SPORT_ORDER = reverse("core:sport_order")


def _post_order(client, keys):
    return client.post(SPORT_ORDER, {"ordered_ids": keys}, content_type="application/json")


def _people_links(tournament):
    slug = {"slug": tournament.slug}
    return {
        "Everyone": reverse("tournament:people", kwargs=slug),
        "Volunteer applications": reverse("tournament:applications", kwargs=slug),
        "Join links": reverse("tournament:join_links", kwargs=slug),
        "Roles": reverse("tournament:roles", kwargs=slug),
    }


def _committee(tournament, sport="soccer"):
    user = UserFactory()
    give_permission(user, tournament, f"{sport}.committee")
    return user


@pytest.mark.sweep
def test_the_people_group_the_displays_item_and_the_applications_badge_follow_the_role(
    client_for, host, public_tournament
):
    """One world read as host, committee, inspector and referee: a sidebar load each, plus the people/mail/roles pages."""
    tournament = public_tournament
    # Only the committee rule: no peer may decide here.
    tournament.volunteers_may_decide_requests = False
    tournament.save(update_fields=["volunteers_may_decide_requests"])
    soccer = LeagueFactory(tournament=tournament, league_type=League.Type.SOCCER)
    rescue = LeagueFactory(tournament=tournament, league_type=League.Type.RESCUE)
    make_applicant(tournament=tournament, leagues=[soccer])
    make_applicant(tournament=tournament, leagues=[soccer])
    make_applicant(tournament=tournament, leagues=[rescue], referee=False)
    PersonFactory(tournament=tournament, status="declined")
    committee = _committee(tournament)
    assert nav_for(host, dashboard(tournament))["nav_application_count"] == 3
    assert nav_for(committee, dashboard(tournament))["nav_application_count"] == 2

    links = _people_links(tournament)
    screens = reverse("tournament:screens", args=[tournament.slug])
    host_client = client_for("host")
    aside = sidebar_html(host_client, dashboard(tournament))
    # People replaces Volunteers; its folded row carries the badge; Roles is there.
    assert "Volunteer Accounts" not in aside
    assert "<span>Volunteers</span>" not in aside
    assert aside.count("<span>People</span>") == 1
    for label, url in links.items():
        assert re.search(rf'href="{url}"><span>{label}</span>', aside), label
    assert re.search(
        r'<span>People</span><span class="side-badge side-fold-badge"[^>]*>3</span>', aside
    )
    # Displays is one item (the chooser and the Next matches menu are gone).
    assert f'href="{screens}"' in aside and "<span>Displays</span>" in aside
    assert 'side-section">Displays<' not in aside
    assert reverse("tournament:venue_screen", args=[tournament.slug]) not in aside
    assert reverse("soccer:next_matches", args=[tournament.slug]) not in aside
    # People and Messages fold, and the current group stays open.
    for node, body, page in [
        ("people", "nav-people", "tournament:people"),
        ("mail", "side-mail-group", "tournament:mail_outgoing"),
    ]:
        assert f'data-nav-node="{node}">' in aside
        toggle = re.search(
            rf'<button type="button" class="side-toggle"[^>]*aria-controls="{body}"[^>]*>', aside
        )
        assert (
            toggle and 'aria-expanded="true"' in toggle.group() and "aria-label=" in toggle.group()
        )
        assert f'id="{body}"' in aside
        current = sidebar_html(host_client, reverse(page, kwargs={"slug": tournament.slug}))
        assert f'data-nav-node="{node}" data-nav-current>' in current, node
    # The Roles item is active on every roles tab.
    for tab in ("roles", "role_permissions"):
        tab_aside = sidebar_html(
            host_client, reverse(f"tournament:{tab}", kwargs={"slug": tournament.slug})
        )
        assert re.search(rf'active"\s+href="{links["Roles"]}"', tab_aside), tab

    # A committee: the badge counts what it may decide, Roles and Everyone but no Join links, and
    # the Roles and Join links items share a gate with their pages.
    client = Client()
    client.force_login(committee)
    aside = sidebar_html(client, dashboard(tournament))
    assert 'title="Waiting for approval (2)">2</span>' in aside
    assert re.search(rf'href="{links["Roles"]}"><span>Roles</span>', aside)
    assert re.search(rf'href="{links["Everyone"]}"><span>Everyone</span>', aside)
    assert f'href="{links["Join links"]}"' not in aside
    assert f'href="{screens}"' in aside and "<span>Displays</span>" in aside
    assert client.get(links["Join links"]).status_code == 403
    # Inspectors and referees get no Displays.
    for who in ("soccer.inspector", "referee"):
        html = sidebar_html(client_for(who), dashboard(tournament))
        assert "<span>Displays</span>" not in html, who
