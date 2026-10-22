"""The sidebar context processor and the app-shell sidebar / drawer markup."""

import datetime
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory
from django.urls import get_resolver, resolve, reverse

from core.context_processors import _TOURNAMENT_SCOPED_NAMESPACES, nav
from core.models import StaffGrant
from core.tests.factories import (
    LeagueFactory,
    RegionAdminFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db

HOME = reverse("core:home")


def nav_for(user, path=HOME, resolver_match=None):
    request = RequestFactory().get(path)
    request.user = user
    request.resolver_match = resolver_match or resolve(path)
    return nav(request)


def sidebar_html(client, url):
    html = client.get(url).content.decode()
    start = html.index('<aside class="sidebar"')
    return html[start : html.index("</aside>", start)]


def dashboard(tournament):
    return reverse("tournament:dashboard", kwargs={"slug": tournament.slug})


def stage_link(name, stage):
    league = stage.league
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": stage.pk}
    return reverse(name, kwargs=kwargs)


@pytest.mark.parametrize(
    ("names", "expected"),
    [(("Ada", "Lovelace"), "Ada Lovelace"), (("", ""), "u@example.test")],
)
def test_display_name_prefers_full_name(names, expected):
    user = UserFactory(email="u@example.test", first_name=names[0], last_name=names[1])
    assert nav_for(user)["display_name"] == expected


def test_anonymous_gets_empty_nav():
    ctx = nav_for(AnonymousUser())
    assert ctx["display_name"] is None
    assert ctx["role_label"] is None
    assert ctx["nav_tournaments"] == []


@pytest.mark.parametrize(
    ("is_superuser", "is_region_admin", "label"),
    [
        (True, False, "site admin"),
        (False, True, "region admin"),
        (True, True, "site admin"),
        (False, False, None),
    ],
)
def test_account_role_label(is_superuser, is_region_admin, label):
    user = UserFactory(is_superuser=is_superuser)
    if is_region_admin:
        RegionAdminFactory(user=user)
    assert nav_for(user)["role_label"] == label


@pytest.mark.parametrize(
    ("is_superuser", "is_region_admin", "membership", "staff_role", "label"),
    [
        (False, False, "host", None, "host"),
        (False, False, None, "rescue.judge", "Rescue judge"),
        (True, False, "host", None, "host"),
        (True, False, None, None, "site admin"),
        (False, True, None, None, "region admin"),
        (False, False, None, None, None),
    ],
)
def test_tournament_role_label_outranks_account_label(
    public_tournament, is_superuser, is_region_admin, membership, staff_role, label
):
    user = UserFactory(is_superuser=is_superuser)
    if is_region_admin:
        RegionAdminFactory(user=user)
    if membership:
        TournamentMembershipFactory(user=user, tournament=public_tournament, role=membership)
    if staff_role:
        StaffGrant.objects.create(user=user, tournament=public_tournament, role=staff_role)
    assert nav_for(user, dashboard(public_tournament))["role_label"] == label


def test_tournaments_with_same_start_date_sort_by_name():
    same_date = datetime.date(2025, 1, 1)
    for name in ("Zeta Cup", "Mu Open", "Alpha Cup"):
        TournamentFactory(name=name, start_date=same_date, is_public=True)
    ctx = nav_for(UserFactory(is_superuser=True))
    assert [t.name for t in ctx["nav_tournaments"]] == ["Alpha Cup", "Mu Open", "Zeta Cup"]


def test_tournament_leagues_stages_and_team_count(public_tournament):
    alpha = LeagueFactory(tournament=public_tournament, abbrev="A", order=1)
    beta = LeagueFactory(tournament=public_tournament, abbrev="B", order=2)
    StageFactory(league=alpha, name="KO", order=2)
    StageFactory(league=alpha, name="RR", order=1)
    StageFactory(league=beta, name="RR", order=1)
    for league, count in ((alpha, 3), (beta, 2)):
        TeamFactory.create_batch(count, league=league)
    ctx = nav_for(UserFactory(), dashboard(public_tournament))
    leagues = ctx["nav_tournament_leagues"]
    assert ctx["current_tournament_slug"] == public_tournament.slug
    assert [lg.abbrev for lg in leagues] == ["A", "B"]
    assert [[s.name for s in lg.nav_stages] for lg in leagues] == [["RR", "KO"], ["RR"]]
    assert ctx["nav_tournament_team_count"] == 5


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


@pytest.mark.parametrize(
    ("role", "expected"),
    [
        ("host", True),
        ("scorer", True),
        ("superuser", True),
        ("region_admin", True),
        ("other_region_admin", False),
        ("viewer", False),
    ],
)
def test_nav_can_enter_results(public_tournament, role, expected):
    user = UserFactory(is_superuser=role == "superuser")
    if role == "host":
        TournamentMembershipFactory(user=user, tournament=public_tournament, role=role)
    elif role == "scorer":
        for staff_role in ("rescue.judge", "soccer.scorekeeper"):
            StaffGrant.objects.create(user=user, tournament=public_tournament, role=staff_role)
    elif role == "region_admin":
        RegionAdminFactory(user=user, region=public_tournament.region)
    elif role == "other_region_admin":
        RegionAdminFactory(user=user)
    ctx = nav_for(user, dashboard(public_tournament))
    assert ctx["nav_can_enter_results"] is expected


def test_nav_query_count(public_tournament, django_assert_num_queries):
    for order in range(3):
        league = LeagueFactory(tournament=public_tournament, order=order)
        StageFactory.create_batch(2, league=league)
    user = UserFactory()
    nav_for(user, dashboard(public_tournament))
    # visible tournaments, region admin, membership, leagues, stages, teams, referee,
    # staff grants (no rescue league here, so no reviewer lookup).
    with django_assert_num_queries(8):
        ctx = nav_for(user, dashboard(public_tournament))
        for league in ctx["nav_tournament_leagues"]:
            list(league.nav_stages)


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


def test_account_row(client):
    client.force_login(UserFactory(first_name="Marek", last_name="Šuppa", is_superuser=True))
    aside = sidebar_html(client, HOME)
    assert "Marek Šuppa · site admin" in aside
    assert f'action="{reverse("accounts:logout")}"' in aside
    assert 'method="post"' in aside
    assert "csrfmiddlewaretoken" in aside
    assert "Sign out" in aside


def test_workspace_sidebar_for_plain_user(client):
    TournamentFactory(is_public=True, name="Alpha Open")
    TournamentFactory(is_public=True, name="Beta Cup")
    client.force_login(UserFactory(first_name="Ada", last_name="Lovelace"))
    aside = sidebar_html(client, HOME)
    assert "Workspace" in aside
    assert f'href="{HOME}"' in aside
    assert "Your tournaments" in aside
    assert aside.count('class="side-item nested"') == 2
    assert "Alpha Open" in aside and "Beta Cup" in aside
    assert "Ada Lovelace ·" not in aside
    assert reverse("core:tournament_create") not in aside
    assert "disabled" not in aside.lower()


def test_region_admin_without_tournaments_gets_create_links(client):
    user = UserFactory()
    RegionAdminFactory(user=user)
    client.force_login(user)
    aside = sidebar_html(client, HOME)
    assert "Your tournaments" in aside
    assert f'href="{reverse("core:tournament_create")}"' in aside
    assert f'href="{reverse("core:catigoal_import")}"' in aside


def test_tournament_sidebar_for_host(client, tournament, league, stage):
    TeamFactory.create_batch(3, league=league)
    LeagueFactory(tournament=tournament)
    user = UserFactory(first_name="Ada", last_name="Lovelace")
    TournamentMembershipFactory(user=user, tournament=tournament, role="host")
    client.force_login(user)
    aside = sidebar_html(client, dashboard(tournament))
    slug = {"slug": tournament.slug}
    assert f'href="{HOME}"' in aside
    assert f'<div class="side-section">{tournament.name}</div>' in aside
    assert '<span class="count">2</span>' in aside  # leagues
    assert '<span class="count">3</span>' in aside  # teams
    assert reverse("tournament:referee_list", kwargs=slug) in aside
    assert reverse("soccer:results_entry", kwargs=slug) in aside
    assert ">Enter results</a>" in aside  # a Soccer tool now
    assert reverse("soccer:dashboard_jump_to_match", kwargs=slug) not in aside
    detail = reverse("tournament:league_detail", kwargs={**slug, "abbrev": league.abbrev})
    assert detail in aside
    assert "IR · Infrared" in aside
    assert stage_link("soccer:stage_progress", stage) in aside
    assert 'class="side-item nested-2"' in aside
    assert "Ada Lovelace · host" in aside
    assert "Schedule" not in aside and "Publish" not in aside


def test_tournament_sidebar_for_viewer_links_stages_to_standings(client, public_tournament, stage):
    client.force_login(UserFactory())
    aside = sidebar_html(client, dashboard(public_tournament))
    assert "Enter result" not in aside
    assert reverse("soccer:results_entry", kwargs={"slug": public_tournament.slug}) not in aside
    assert stage_link("soccer:stage_standings", stage) in aside
    assert stage_link("soccer:stage_progress", stage) not in aside


def _sport_groups(client, url):
    return {group.sport.key: group for group in client.get(url).context["nav_sports"]}


def test_leagues_sit_under_their_sport_and_only_present_sports_get_a_group(host_client, tournament):
    LeagueFactory(tournament=tournament, abbrev="SO", order=1)
    LeagueFactory(tournament=tournament, abbrev="RL", order=2, league_type="rescue")
    LeagueFactory(tournament=tournament, abbrev="RM", order=3, league_type="rescue")
    groups = _sport_groups(host_client, dashboard(tournament))
    assert [key for key in groups] == ["rescue", "soccer"], "rescue first, no OnStage group"
    assert [league.abbrev for league in groups["rescue"].leagues] == ["RL", "RM"]
    assert [league.abbrev for league in groups["soccer"].leagues] == ["SO"]
    aside = sidebar_html(host_client, dashboard(tournament))
    assert f'href="{reverse("rescue:landing", kwargs={"slug": tournament.slug})}"' in aside
    assert f'href="{reverse("soccer:landing", kwargs={"slug": tournament.slug})}"' in aside


def test_a_one_sport_tournament_shows_only_that_sport(host_client, tournament, league):
    aside = sidebar_html(host_client, dashboard(tournament))
    assert list(_sport_groups(host_client, dashboard(tournament))) == ["soccer"]
    assert reverse("rescue:landing", kwargs={"slug": tournament.slug}) not in aside


def test_the_current_leagues_stages_start_open_and_the_others_folded(host_client, tournament):
    here = LeagueFactory(tournament=tournament, abbrev="IR")
    other = LeagueFactory(tournament=tournament, abbrev="LW")
    for league in (here, other):
        StageFactory(league=league, stage_type="round_robin")
    url = reverse("tournament:league_detail", kwargs={"slug": tournament.slug, "abbrev": "IR"})
    aside = sidebar_html(host_client, url)
    assert f'id="nav-league-{here.pk}">' in aside
    assert f'id="nav-league-{other.pk}" hidden>' in aside
    assert _sport_groups(host_client, url)["soccer"].current


@pytest.mark.parametrize(
    ("staff_role", "shown", "hidden"),
    [
        (None, {"Rounds", "Documents", "Referees", "Enter results", "Volunteers"}, set()),
        ("rescue.committee", {"Rounds", "Documents", "Volunteers"}, {"Enter results"}),
        ("soccer.scorekeeper", {"Referees", "Enter results"}, {"Rounds", "Volunteers"}),
    ],
)
def test_sport_tools_follow_the_callers_roles(
    client, public_tournament, host, staff_role, shown, hidden
):
    LeagueFactory(tournament=public_tournament, abbrev="SO")
    LeagueFactory(tournament=public_tournament, abbrev="RL", league_type="rescue")
    user = host
    if staff_role:
        user = UserFactory()
        StaffGrant.objects.create(user=user, tournament=public_tournament, role=staff_role)
    client.force_login(user)
    groups = _sport_groups(client, dashboard(public_tournament))
    tools = {tool.label for group in groups.values() for tool in group.tools}
    assert shown <= tools
    assert not hidden & tools


TOPBAR_BUTTON = 'class="btn btn-sm btn-outline-primary topbar-enter-results"'


def topbar_html(client, url):
    html = client.get(url).content.decode()
    return html[html.index('<header class="topbar"') : html.index("</header>")]


@pytest.mark.parametrize(
    ("role", "shown"),
    [("host", True), ("scorer", True), ("viewer", False), ("anon", False)],
)
def test_topbar_enter_results_button(client_for, public_tournament, role, shown):
    slug = {"slug": public_tournament.slug}
    topbar = topbar_html(client_for(role), reverse("tournament:dashboard", kwargs=slug))
    assert (TOPBAR_BUTTON in topbar) is shown
    assert (f'href="{reverse("soccer:results_entry", kwargs=slug)}"' in topbar) is shown


def test_topbar_enter_results_button_on_pages_extending_base_directly(scorer_client, tournament):
    grid_url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
    topbar = topbar_html(scorer_client, grid_url)
    assert TOPBAR_BUTTON in topbar
    assert f'href="{grid_url}"' in topbar


def test_topbar_enter_results_button_needs_a_tournament(host_client):
    assert TOPBAR_BUTTON not in topbar_html(host_client, HOME)


SPORT_ORDER = reverse("core:sport_order")


def _post_order(client, keys):
    return client.post(SPORT_ORDER, {"ordered_ids": keys}, content_type="application/json")


def test_a_dragged_sport_order_is_kept_on_the_user_for_the_next_visit(
    host_client, host, tournament
):
    LeagueFactory(tournament=tournament, abbrev="SO")
    LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    assert _post_order(host_client, ["soccer", "rescue"]).status_code == 204
    host_client.logout()
    host_client.force_login(host)
    assert list(_sport_groups(host_client, dashboard(tournament))) == ["soccer", "rescue"]


def test_moving_the_sports_one_tournament_shows_leaves_the_others_in_their_slots(
    host_client, host, tournament
):
    LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    LeagueFactory(tournament=tournament, abbrev="OS", league_type="onstage")
    _post_order(host_client, ["soccer", "rescue", "onstage"])
    _post_order(host_client, ["onstage", "rescue"])
    assert list(_sport_groups(host_client, dashboard(tournament))) == ["onstage", "rescue"]
    host.refresh_from_db()
    assert host.nav_sport_order == ["soccer", "onstage", "rescue"]


@pytest.mark.parametrize("keys", [["soccer", "soccer"], ["chess"], "soccer", [1]])
def test_a_bad_sport_order_is_refused_and_changes_nothing(host_client, host, keys):
    assert _post_order(host_client, keys).status_code == 400
    host.refresh_from_db()
    assert host.nav_sport_order == []


def test_saving_a_sport_order_needs_a_login(client):
    assert _post_order(client, ["soccer"]).status_code == 302


def test_a_stage_page_is_marked_in_the_tree_not_on_the_leagues_item(host_client, tournament):
    league = LeagueFactory(tournament=tournament, abbrev="SO")
    stage = StageFactory(league=league, stage_type="round_robin")
    leagues_link = f'href="{reverse("tournament:league_list", kwargs={"slug": tournament.slug})}"'
    stage_page = sidebar_html(host_client, stage_link("soccer:stage_progress", stage))
    assert f'side-item active" {leagues_link}' not in stage_page
    listing = sidebar_html(
        host_client, reverse("tournament:league_list", kwargs={"slug": tournament.slug})
    )
    assert f'side-item active" {leagues_link}' in listing
