"""Volunteer list and sport pages: filters, statistics and the grid."""

from urllib.parse import quote

import pytest
from django.test import Client

from core.models import StaffGrant
from core.roles import ROLES
from core.tests.factories import (
    LeagueFactory,
    UserFactory,
    VolunteerAssignmentFactory,
    VolunteerFactory,
    VolunteerRoleFactory,
)
from core.tests.volunteer_views_helpers import _committee_client, _sport_url, _url
from core.tests.volunteer_views_helpers import _public_tournament as _public_tournament
from core.tests.volunteer_views_helpers import tour as tour
from core.tests.volunteer_views_helpers import vocabulary as vocabulary
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db


@pytest.fixture
def roster(tournament, vocabulary):
    """Four volunteers, listed in this order: league type first, unset ones last."""
    judge = VolunteerFactory(
        tournament=tournament, first_name="Ada", last_name="Judge", league_type="rescue"
    )
    VolunteerAssignmentFactory(volunteer=judge, role=vocabulary["maze"])
    return {
        "judge": judge,
        "wisher": VolunteerFactory(
            tournament=tournament,
            first_name="Grace",
            last_name="Wisher",
            league_type="soccer",
            preferences="Anything with a stopwatch",
        ),
        "bystander": VolunteerFactory(tournament=tournament, last_name="Bystander"),
        "scorer": VolunteerFactory(
            tournament=tournament, last_name="Scorer", staff_roles=["soccer.scorekeeper"]
        ),
    }


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        pytest.param({}, ["judge", "wisher", "bystander", "scorer"], id="all, presorted"),
        pytest.param({"q": "ada"}, ["judge"], id="search name"),
        pytest.param({"q": "stopwatch"}, ["wisher"], id="search preferences"),
        pytest.param({"role": "maze"}, ["judge"], id="custom role"),
        pytest.param({"role": "soccer.scorekeeper"}, ["scorer"], id="built-in role"),
        pytest.param(
            {"unassigned": "1"}, ["wisher", "bystander"], id="no role: built-in counts as one"
        ),
        pytest.param({"league_type": "soccer"}, ["wisher"], id="league type"),
        pytest.param({"league_type": "none"}, ["bystander", "scorer"], id="league type not set"),
        pytest.param(
            {"role": "abc", "league_type": "?"},
            ["judge", "wisher", "bystander", "scorer"],
            id="garbage values filter nothing",
        ),
    ],
)
def test_list_filters_narrow_the_rows(
    host_client, tournament, vocabulary, roster, params, expected
):
    if params.get("role") in vocabulary:
        params = {**params, "role": vocabulary[params["role"]].pk}

    response = host_client.get(_url("volunteer_list", tournament), params)

    assert response.status_code == 200
    assert list(response.context["volunteers"]) == [roster[key] for key in expected]


def test_a_sports_page_lists_and_counts_only_that_sports_volunteers(
    host_client, tournament, vocabulary
):
    judge = VolunteerFactory(tournament=tournament, league_type="rescue")
    VolunteerAssignmentFactory(volunteer=judge, role=vocabulary["maze"])
    idle = VolunteerFactory(tournament=tournament, league_type="rescue")
    keeper = VolunteerFactory(tournament=tournament, league_type="soccer")
    VolunteerAssignmentFactory(volunteer=keeper, role=vocabulary["timekeeper"])
    VolunteerFactory(tournament=tournament)

    response = host_client.get(_sport_url("rescue", tournament), {"league_type": "soccer"})

    assert set(response.context["volunteers"]) == {judge, idle}, "the sport is not a filter"
    assert response.context["stats_totals"]["volunteers"] == 2
    assert response.context["stats_totals"]["without_role"] == 1
    counts = {
        (group["label"], role["name"]): role["volunteer_count"]
        for group in response.context["stats_groups"]
        if group["label"] == "RES · Rescue"
        for role in group["roles"]
    }
    assert counts == {("RES · Rescue", "Maze Judge"): 1}


def test_a_committee_sees_names_but_no_host_only_links(client, tournament):
    volunteer = VolunteerFactory(tournament=tournament, league_type="rescue", last_name="Lovelace")
    response = _committee_client(client, tournament, "rescue").get(_sport_url("rescue", tournament))
    html = response.content.decode()
    assert "Lovelace" in html
    assert _url("volunteer_edit", tournament, pk=volunteer.pk) not in html
    assert _url("volunteer_create", tournament) not in html


def test_the_statistics_cover_the_whole_tournament_whatever_the_filter(
    host_client, tournament, vocabulary
):
    desk = VolunteerRoleFactory(tournament=tournament, league=None, name="Desk")
    busy = VolunteerFactory(tournament=tournament, league_type="rescue")
    VolunteerAssignmentFactory(volunteer=busy, role=vocabulary["maze"])
    VolunteerAssignmentFactory(volunteer=busy, role=desk)
    single = VolunteerFactory(tournament=tournament, league_type="soccer")
    VolunteerAssignmentFactory(volunteer=single, role=vocabulary["maze"])
    VolunteerFactory(tournament=tournament, staff_roles=["rescue.judge"])
    VolunteerFactory(tournament=tournament)  # no role yet

    ctx = host_client.get(_url("volunteer_list", tournament), {"league_type": "rescue"}).context

    assert list(ctx["volunteers"]) == [busy]
    assert ctx["stats_totals"] == {
        "volunteers": 4,
        "assignments": 4,
        "without_role": 1,
        "several_roles": 1,
    }
    counts = {
        (group["label"], role["name"]): role["volunteer_count"]
        for group in ctx["stats_groups"]
        for role in group["roles"]
    }
    assert counts[("Built-in roles", "Rescue judge")] == 1, "built-in roles count too"
    assert counts[("Built-in roles", "Scorekeeper")] == 0
    assert {key: n for key, n in counts.items() if key[0] != "Built-in roles"} == {
        ("RES · Rescue", "Maze Judge"): 2,
        ("SOC · Soccer", "Timekeeper"): 0,
        ("General roles", "Desk"): 1,
    }


def test_the_grid_lays_out_filtered_rows_against_the_roles_that_matter(
    host_client, tournament, vocabulary
):
    general = VolunteerRoleFactory(tournament=tournament, league=None, name="Registration")
    onstage = LeagueFactory(
        tournament=tournament, name="Dance", abbrev="OSD", order=3, league_type="onstage"
    )
    VolunteerRoleFactory(tournament=tournament, league=onstage, name="Dance Judge")
    ada = VolunteerFactory(
        tournament=tournament, last_name="Ada", league_type="rescue", staff_roles=["rescue.judge"]
    )
    VolunteerAssignmentFactory(volunteer=ada, role=general)
    VolunteerAssignmentFactory(volunteer=ada, role=vocabulary["timekeeper"])
    VolunteerFactory(tournament=tournament, last_name="Fan", league_type="soccer")

    response = host_client.get(
        _url("volunteer_list", tournament), {"view": "grid", "league_type": "rescue"}
    )

    assert list(response.context["volunteers"]) == [ada], "the filters narrow the grid too"
    groups = response.context["grid_groups"]
    assert [g.label for g in groups] == [
        "Built-in roles",
        "General roles",
        "RES · Rescue",
        # Soccer stays because Ada holds a soccer role; OnStage is nobody's business here.
        "SOC · Soccer",
    ]
    assert len(groups[0].options) == len(ROLES), "every built-in role is a column"
    cells = {c["token"]: c["checked"] for c in response.context["volunteers"][0].grid_cells}
    assert cells["rescue.judge"] is True
    assert cells["soccer.scorekeeper"] is False
    assert cells[str(general.pk)] is True
    assert cells[str(vocabulary["maze"].pk)] is False
    assert cells[str(vocabulary["timekeeper"].pk)] is True
    assert response.context["layout_queries"] == {
        "table": "league_type=rescue",
        "grid": "league_type=rescue&view=grid",
    }, "switching layout keeps the filters"


def test_the_list_posts_back_the_staff_roles_each_row_shows(host_client, tournament):
    judge = VolunteerFactory(tournament=tournament, staff_roles=["rescue.judge"])

    for params in ({}, {"view": "grid"}):
        body = host_client.get(_url("volunteer_list", tournament), params).content.decode()
        assert f'name="shown_{judge.pk}" value="rescue.judge"' in body


def test_sidebar_shows_volunteers_only_to_managers(client_for, tournament):
    host_page = client_for("host").get(_url("dashboard", tournament))
    assert b"Volunteers" in host_page.content
    scorer_page = client_for("scorer").get(_url("dashboard", tournament))
    assert b"Volunteers" not in scorer_page.content


@pytest.fixture
def volunteer(tour):
    return VolunteerFactory(tournament=tour, first_name="Ada", last_name="Lovelace")


def _listed(host_client, tour, **params):
    response = host_client.get(_url("volunteer_list", tour), params)
    assert response.status_code == 200
    return list(response.context["volunteers"])


def test_the_role_filter_and_no_role_filter_see_built_in_roles(host_client, tour, vocabulary):
    scorer = VolunteerFactory(tournament=tour, last_name="Scorer", user=UserFactory())
    StaffGrant.objects.create(tournament=tour, user=scorer.user, role="soccer.scorekeeper")
    nobody = VolunteerFactory(tournament=tour, last_name="Nobody")

    def listed(**params):
        return set(_listed(host_client, tour, **params))

    assert listed(role="soccer.scorekeeper") == {scorer}
    assert listed(role="rescue.judge") == set()
    assert listed(unassigned="1") == {nobody}, "holding a built-in role counts as having a role"


def test_the_league_type_filter_reads_the_hosts_pick(host_client, tour, vocabulary):
    soccer = VolunteerFactory(tournament=tour, last_name="Soccerly", league_type="soccer")
    rescue = VolunteerFactory(tournament=tour, last_name="Rescuely", league_type="rescue")
    unset = VolunteerFactory(tournament=tour, last_name="Unset")

    def listed(**params):
        return set(_listed(host_client, tour, **params))

    assert listed(league_type="soccer") == {soccer}
    assert listed(league_type="rescue") == {rescue}
    assert listed(league_type="none") == {unset}
    assert listed(league_type="nonsense") == {soccer, rescue, unset}


def test_a_sports_page_lists_only_that_sports_volunteers(host_client, tour, vocabulary):
    soccer = VolunteerFactory(tournament=tour, last_name="Soccerly", league_type="soccer")
    rescue = VolunteerFactory(tournament=tour, last_name="Rescuely", league_type="rescue")
    VolunteerFactory(tournament=tour, last_name="Unset")

    def listed(sport, **params):
        return set(host_client.get(_sport_url(sport, tour), params).context["volunteers"])

    assert listed("rescue") == {rescue}
    assert listed("soccer") == {soccer}
    assert listed("rescue", league_type="soccer") == {rescue}, "the sport is not a filter"


def test_a_sports_page_counts_only_that_sport(host_client, tour, vocabulary):
    judge = VolunteerFactory(tournament=tour, league_type="rescue")
    VolunteerAssignmentFactory(volunteer=judge, role=vocabulary["maze"])
    VolunteerFactory(tournament=tour, league_type="rescue")
    keeper = VolunteerFactory(tournament=tour, league_type="soccer")
    VolunteerAssignmentFactory(volunteer=keeper, role=vocabulary["timekeeper"])

    ctx = host_client.get(_sport_url("rescue", tour)).context
    assert ctx["stats_totals"]["volunteers"] == 2
    assert ctx["stats_totals"]["without_role"] == 1
    assert _role_counts(ctx["stats_groups"]) == {("RES · Rescue", "Maze Judge"): 1}


@pytest.mark.parametrize("sport", ["rescue", "soccer"])
def test_sport_pages_are_for_hosts_and_that_sports_committee(client_for, client, tour, sport):
    assert_access(
        client_for, _sport_url(sport, tour), anon="login", viewer=403, scorer=403, host=200
    )
    other = "soccer" if sport == "rescue" else "rescue"
    _committee_client(client, tour, sport)
    assert client.get(_sport_url(sport, tour)).status_code == 200
    assert client.get(_sport_url(other, tour)).status_code == 403
    assert client.get(_url("volunteer_list", tour)).status_code == 403


def test_the_list_shows_preferences_and_every_held_role(host_client, tour, vocabulary):
    volunteer = VolunteerFactory(
        tournament=tour, preferences="Maze judge, else referee", user=UserFactory()
    )
    VolunteerAssignmentFactory(volunteer=volunteer, role=vocabulary["maze"])
    StaffGrant.objects.create(tournament=tour, user=volunteer.user, role="rescue.judge")

    body = host_client.get(_url("volunteer_list", tour)).content.decode()
    assert "Maze judge, else referee" in body
    assert "Rescue judge, RES Maze Judge" in body, "built-in roles first, then custom ones"


def test_the_list_is_presorted_by_league_type(host_client, tour, vocabulary):
    unsorted = VolunteerFactory(tournament=tour, first_name="X", last_name="Zulu")
    soccer = VolunteerFactory(
        tournament=tour, first_name="X", last_name="Alpha", league_type="soccer"
    )
    rescue = VolunteerFactory(
        tournament=tour, first_name="X", last_name="Bravo", league_type="rescue"
    )
    rescue_too = VolunteerFactory(
        tournament=tour, first_name="X", last_name="Charlie", league_type="rescue"
    )

    assert _listed(host_client, tour) == [rescue, rescue_too, soccer, unsorted], (
        "rescue before soccer, both before the volunteers with no league set"
    )


def test_each_row_offers_not_set_and_the_picked_type(host_client, tour, vocabulary):
    VolunteerFactory(tournament=tour)
    VolunteerFactory(tournament=tour, league_type="onstage")

    body = host_client.get(_url("volunteer_list", tour)).content.decode()
    assert '<option value="">— not set —</option>' in body
    assert '<option value="onstage" selected>OnStage</option>' in body


def test_the_statistics_count_assignments_and_volunteers(host_client, tour, vocabulary):
    desk = VolunteerRoleFactory(tournament=tour, league=None, name="Desk")
    busy = VolunteerFactory(tournament=tour)
    VolunteerAssignmentFactory(volunteer=busy, role=vocabulary["maze"])
    VolunteerAssignmentFactory(volunteer=busy, role=desk)
    single = VolunteerFactory(tournament=tour)
    VolunteerAssignmentFactory(volunteer=single, role=vocabulary["maze"])
    VolunteerFactory(tournament=tour)  # no role yet

    ctx = host_client.get(_url("volunteer_list", tour)).context
    assert ctx["stats_totals"] == {
        "volunteers": 3,
        "assignments": 3,
        "without_role": 1,
        "several_roles": 1,
    }
    assert _role_counts(ctx["stats_groups"]) == {
        ("RES · Rescue", "Maze Judge"): 2,
        ("SOC · Soccer", "Timekeeper"): 0,
        ("General roles", "Desk"): 1,
    }


def test_the_statistics_count_built_in_roles_too(host_client, tour, vocabulary):
    judge = VolunteerFactory(tournament=tour, user=UserFactory())
    StaffGrant.objects.create(tournament=tour, user=judge.user, role="rescue.judge")
    VolunteerAssignmentFactory(volunteer=judge, role=vocabulary["maze"])
    scorer = VolunteerFactory(tournament=tour, user=UserFactory())
    StaffGrant.objects.create(tournament=tour, user=scorer.user, role="soccer.scorekeeper")
    VolunteerFactory(tournament=tour)

    ctx = host_client.get(_url("volunteer_list", tour)).context
    assert ctx["stats_totals"] == {
        "volunteers": 3,
        "assignments": 3,
        "without_role": 1,
        "several_roles": 1,
    }
    builtin = next(g for g in ctx["stats_groups"] if g["label"] == "Built-in roles")
    counts = {role["name"]: role["volunteer_count"] for role in builtin["roles"]}
    assert counts["Rescue judge"] == 1
    assert counts["Scorekeeper"] == 1
    assert counts["Robot inspector"] == 0


def _role_counts(groups) -> dict:
    """Role counts for the custom roles; the built-in roles group is not what these tests pin."""
    return {
        (group["label"], role["name"]): role["volunteer_count"]
        for group in groups
        if group["label"] != "Built-in roles"
        for role in group["roles"]
    }


def test_the_statistics_ignore_the_filters(host_client, tour, vocabulary):
    """Filtering to one league must not hide how much of the rest is still unstaffed."""
    rescue = VolunteerFactory(tournament=tour, league_type="rescue")
    VolunteerAssignmentFactory(volunteer=rescue, role=vocabulary["maze"])
    soccer = VolunteerFactory(tournament=tour, league_type="soccer")
    VolunteerAssignmentFactory(volunteer=soccer, role=vocabulary["timekeeper"])

    ctx = host_client.get(_url("volunteer_list", tour), {"league_type": "rescue"}).context
    assert list(ctx["volunteers"]) == [rescue]
    assert ctx["stats_totals"]["volunteers"] == 2
    assert _role_counts(ctx["stats_groups"]) == {
        ("RES · Rescue", "Maze Judge"): 1,
        ("SOC · Soccer", "Timekeeper"): 1,
    }


def test_the_list_links_edit_back_to_itself(host_client, tour, vocabulary):
    VolunteerFactory(tournament=tour, league_type="rescue")
    url = f"{_url('volunteer_list', tour)}?league_type=rescue"
    body = host_client.get(url).content.decode()
    assert f"next={quote(url, safe='/')}" in body


def test_garbage_filter_values_do_not_break_the_page(host_client, tour):
    response = host_client.get(_url("volunteer_list", tour), {"role": "abc", "league_type": "?"})
    assert response.status_code == 200
    assert response.context["filters"]["role"] == ""


def test_a_committee_sees_the_league_select_read_only(client, host, tour, vocabulary):
    volunteer = VolunteerFactory(tournament=tour, league_type="rescue")
    name = f'name="row_type_{volunteer.pk}"'
    committee_html = _committee_client(client, tour, "rescue").get(_sport_url("rescue", tour))
    committee_html = committee_html.content.decode()
    select = committee_html[committee_html.index(name) :].split(">", 1)[0]
    assert "disabled" in select
    # A disabled select is not submitted: the hidden copy keeps the no-JS save working.
    hidden = f'<input type="hidden" {name} value="rescue">'
    assert hidden in committee_html
    host_client = Client()  # `client` is now logged in as the committee
    host_client.force_login(host)
    host_html = host_client.get(_sport_url("rescue", tour)).content.decode()
    assert "disabled" not in host_html[host_html.index(name) :].split(">", 1)[0]
    assert f'<input type="hidden" {name}' not in host_html


def test_several_disciplines_and_roles_can_be_picked_in_the_filters(
    host_client, tournament, vocabulary, roster
):
    both = host_client.get(
        _url("volunteer_list", tournament), {"league_type": ["soccer", "rescue"]}
    )
    assert {roster["judge"], roster["wisher"]} <= set(both.context["volunteers"])
    assert roster["bystander"] not in set(both.context["volunteers"])
    assert both.context["filters"]["league_types"] == ["soccer", "rescue"]
    assert 'name="league_type"' in both.content.decode()
    roles = host_client.get(
        _url("volunteer_list", tournament),
        {"role": [str(vocabulary["maze"].pk), "soccer.scorekeeper"]},
    )
    assert {roster["judge"], roster["scorer"]} == set(roles.context["volunteers"])
