"""The sidebar context processor and the app-shell sidebar / drawer markup."""

import re
from types import SimpleNamespace

import pytest
from django.test import RequestFactory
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


@pytest.mark.parametrize(
    ("names", "expected"),
    [(("", ""), "u@example.test")],
)
def test_display_name_prefers_full_name(names, expected):
    user = UserFactory(email="u@example.test", first_name=names[0], last_name=names[1])
    assert nav_for(user)["display_name"] == expected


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
        give_permission(user, public_tournament, staff_role)
    assert nav_for(user, dashboard(public_tournament))["role_label"] == label


def test_a_referee_with_a_staff_role_is_labelled_a_referee_too(public_tournament):
    """W-25: the banner says referee, so the chip must not say only the staff role."""
    from soccer.tests.factories import RefereeFactory

    user = UserFactory()
    referee = RefereeFactory(tournament=public_tournament, person__user=user)
    assert nav_for(user, dashboard(public_tournament)).get("role_label") == "Referee"
    give_permission(user, public_tournament, "soccer.inspector")
    # The staff role by its name here (core.people.service.role_names).
    label = nav_for(user, dashboard(public_tournament))["role_label"]
    assert label == "Referee, Soccer: Robot inspector"
    # The referee role says referee itself: never twice.
    give_role(referee.person, referee_role(public_tournament))
    label = nav_for(user, dashboard(public_tournament))["role_label"]
    assert label == "Referee, Soccer: Robot inspector"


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
        for staff_role in ("rescue.judge", "soccer.committee"):
            give_permission(user, public_tournament, staff_role)
    elif role == "region_admin":
        RegionAdminFactory(user=user, region=public_tournament.region)
    elif role == "other_region_admin":
        RegionAdminFactory(user=user)
    ctx = nav_for(user, dashboard(public_tournament))
    assert (Cap.RESULTS_ENTER in ctx["nav_soccer_caps"]) is expected


def test_anonymous_shell_has_no_sidebar_or_drawer(client):
    html = client.get(HOME).content.decode()
    for marker in ("nav-toggle", "nav-scrim", 'id="app-sidebar"', "Sign out"):
        assert marker not in html


def test_authenticated_shell_has_drawer_hooks(client):
    client.force_login(UserFactory(is_superuser=True))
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


@pytest.mark.parametrize("abbrev", ["IR", "ir"], ids=["as-stored", "lowercase-url"])
def test_the_current_leagues_stages_start_open_and_the_others_folded(
    host_client, tournament, abbrev
):
    here = LeagueFactory(tournament=tournament, abbrev="IR")
    other = LeagueFactory(tournament=tournament, abbrev="LW")
    for league in (here, other):
        StageFactory(league=league, stage_type="round_robin")
    url = reverse("tournament:league_detail", kwargs={"slug": tournament.slug, "abbrev": abbrev})
    aside = sidebar_html(host_client, url)
    assert f'id="nav-league-{here.pk}">' in aside
    assert f'id="nav-league-{other.pk}" hidden>' in aside
    assert _sport_groups(host_client, url)["soccer"].current


@pytest.mark.parametrize(
    ("staff_role", "shown", "hidden"),
    [
        (None, {"Ranking", "Documents", "Referees", "Enter results", "People"}, set()),
        ("rescue.committee", {"Ranking", "Documents", "People"}, {"Enter results"}),
        ("soccer.committee", {"Referees", "Enter results", "People"}, set()),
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
        give_permission(user, public_tournament, staff_role)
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
    html = get_home(host_client).content.decode()
    assert TOPBAR_BUTTON not in html[html.index('<header class="topbar"') : html.index("</header>")]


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


def test_league_detail_highlights_only_the_nested_league(client, tournament, league, stage):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="host")
    client.force_login(user)
    url = reverse(
        "tournament:league_detail", kwargs={"slug": tournament.slug, "abbrev": league.abbrev}
    )
    aside = sidebar_html(client, url)
    assert len(re.findall(r'class="side-item[^"]* active"', aside)) == 1
    assert re.search(rf'side-item nested active"\s+href="{url}"', aside)


def test_standings_page_highlights_only_the_nested_stage_link(host_client, tournament):
    league = LeagueFactory(tournament=tournament, abbrev="SO")
    stage = StageFactory(league=league, stage_type="round_robin")
    aside = sidebar_html(host_client, stage_link("soccer:stage_standings", stage))
    assert len(re.findall(r'class="side-item[^"]* active"', aside)) == 1
    progress = stage_link("soccer:stage_progress", stage)
    assert re.search(rf'side-item nested-2 active"\s+href="{progress}"', aside)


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


def test_people_group_replaces_volunteers_and_volunteer_accounts(host_client, tournament):
    aside = sidebar_html(host_client, dashboard(tournament))
    assert "Volunteer Accounts" not in aside
    assert "<span>Volunteers</span>" not in aside
    assert aside.count("<span>People</span>") == 1
    for label, url in _people_links(tournament).items():
        assert re.search(rf'href="{url}"><span>{label}</span>', aside), label


def test_applications_badge_counts_decidable_applied_people(client, tournament):
    # Only the committee rule: no peer may decide here.
    tournament.volunteers_may_decide_requests = False
    tournament.save(update_fields=["volunteers_may_decide_requests"])
    soccer = LeagueFactory(tournament=tournament, league_type=League.Type.SOCCER)
    rescue = LeagueFactory(tournament=tournament, league_type=League.Type.RESCUE)
    make_applicant(tournament=tournament, leagues=[soccer])
    make_applicant(tournament=tournament, leagues=[soccer])
    make_applicant(tournament=tournament, leagues=[rescue], referee=False)
    PersonFactory(tournament=tournament, status="declined")
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=tournament, role="host")
    committee = _committee(tournament)

    assert nav_for(host, dashboard(tournament))["nav_application_count"] == 3
    assert nav_for(committee, dashboard(tournament))["nav_application_count"] == 2
    client.force_login(committee)
    aside = sidebar_html(client, dashboard(tournament))
    assert 'title="Waiting for approval (2)">2</span>' in aside


def test_roles_link_for_organizers_and_a_committee(client, host_client, tournament):
    roles = _people_links(tournament)["Roles"]
    assert f'href="{roles}"' in sidebar_html(host_client, dashboard(tournament))
    client.force_login(_committee(tournament))
    aside = sidebar_html(client, dashboard(tournament))
    assert re.search(rf'href="{roles}"><span>Roles</span>', aside)
    # The Roles item and its page share one gate: the committee edits its sport's rules there.
    assert client.get(roles).status_code == 200


def test_a_committee_gets_everyone_but_not_join_links(client, tournament):
    links = _people_links(tournament)
    client.force_login(_committee(tournament))
    aside = sidebar_html(client, dashboard(tournament))
    assert re.search(rf'href="{links["Everyone"]}"><span>Everyone</span>', aside)
    assert f'href="{links["Join links"]}"' not in aside
    # The Join links item and its page share one gate.
    assert client.get(links["Join links"]).status_code == 403


@pytest.mark.parametrize(("node", "body"), [("people", "nav-people"), ("mail", "side-mail-group")])
def test_people_and_messages_fold_and_the_current_group_stays_open(
    host_client, tournament, node, body
):
    aside = sidebar_html(host_client, dashboard(tournament))
    assert f'data-nav-node="{node}">' in aside
    toggle = re.search(
        rf'<button type="button" class="side-toggle"[^>]*aria-controls="{body}"[^>]*>', aside
    )
    assert toggle and 'aria-expanded="true"' in toggle.group() and "aria-label=" in toggle.group()
    assert f'id="{body}"' in aside
    page = {"people": "tournament:people", "mail": "tournament:mail_outgoing"}[node]
    aside = sidebar_html(host_client, reverse(page, kwargs={"slug": tournament.slug}))
    assert f'data-nav-node="{node}" data-nav-current>' in aside


def test_folded_people_row_carries_the_applications_badge(host_client, tournament):
    make_applicant(tournament=tournament, leagues=[LeagueFactory(tournament=tournament)])
    aside = sidebar_html(host_client, dashboard(tournament))
    assert re.search(
        r'<span>People</span><span class="side-badge side-fold-badge"[^>]*>1</span>', aside
    )


def test_organizers_get_displays_above_the_leagues(client_for, public_tournament, league):
    t = public_tournament
    rescue = LeagueFactory(tournament=t, abbrev="RL", name="Rescue Line", league_type="rescue")
    html = sidebar_html(client_for("host"), reverse("tournament:dashboard", args=[t.slug]))
    assert html.index('side-section">Displays<') < html.index(
        'aria-controls="nav-leagues">Leagues<'
    )
    displays = html[
        html.index('side-section">Displays<') : html.index('aria-controls="nav-leagues">Leagues<')
    ]
    screen = reverse("tournament:venue_screen", args=[t.slug])
    assert f'action="{screen}" method="get" target="_blank"' in displays
    assert f"Infrared ({league.abbrev})" in displays
    assert f"Rescue Line ({rescue.abbrev})" in displays
    assert "Rotate, one league per page" in displays and "One combined list" in displays
    # Both Next matches screens, Soccer only.
    assert reverse("soccer:next_matches", args=[t.slug]) in displays
    assert reverse("soccer:league_next_matches", args=[t.slug, league.abbrev]) in displays
    assert reverse("soccer:league_next_matches", args=[t.slug, rescue.abbrev]) not in displays


def test_displays_group_the_leagues_by_sport_and_link_the_saved_screens(
    client_for, public_tournament, league
):
    t = public_tournament
    LeagueFactory(tournament=t, abbrev="RL", name="Rescue Line", league_type="rescue")
    html = sidebar_html(client_for("host"), reverse("tournament:dashboard", args=[t.slug]))
    displays = html[
        html.index('side-section">Displays<') : html.index('aria-controls="nav-leagues">Leagues<')
    ]
    soccer, rescue = displays.index(">Soccer<"), displays.index(">Rescue<")
    assert soccer < displays.index(f"Infrared ({league.abbrev})") < rescue
    assert rescue < displays.index("Rescue Line (RL)")
    assert reverse("tournament:screens", args=[t.slug]) in displays
    # The options beyond the leagues and the mode sit folded under "More options".
    more = displays[displays.index("More options") :]
    for name in ("show", "now", "every", "next", "results", "top", "qr", "size", "orient"):
        assert f'name="{name}"' in more


def test_a_committee_gets_the_saved_screens_link_and_an_inspector_does_not(
    client_for, public_tournament, league
):
    t = public_tournament
    page = reverse("tournament:dashboard", args=[t.slug])
    screens = reverse("tournament:screens", args=[t.slug])
    assert screens in sidebar_html(client_for("soccer.committee"), page)
    assert screens not in sidebar_html(client_for("soccer.inspector"), page)


def test_displays_on_a_private_tournament_has_no_screen_chooser(client_for, tournament, league):
    html = sidebar_html(client_for("host"), reverse("tournament:dashboard", args=[tournament.slug]))
    displays = html[
        html.index('side-section">Displays<') : html.index('aria-controls="nav-leagues">Leagues<')
    ]
    assert "opens once the tournament is public" in displays
    assert reverse("tournament:venue_screen", args=[tournament.slug]) not in displays
    assert reverse("soccer:next_matches", args=[tournament.slug]) in displays


def test_referees_get_no_displays(client_for, public_tournament, league):
    t = public_tournament
    html = sidebar_html(client_for("referee"), reverse("tournament:dashboard", args=[t.slug]))
    assert 'side-section">Displays<' not in html
