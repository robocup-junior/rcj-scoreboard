import io
from urllib.parse import quote

import pytest
from django.db import IntegrityError
from django.urls import reverse

from core.csv_import_volunteer import COLUMN_ORDER
from core.models import StaffGrant, Volunteer, VolunteerRole
from core.roles import ROLES
from core.tests.factories import (
    LeagueFactory,
    UserFactory,
    VolunteerAssignmentFactory,
    VolunteerEventFactory,
    VolunteerFactory,
    VolunteerRoleFactory,
)
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db

HEADER = ",".join(COLUMN_ORDER)


def _url(name, tour, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tour.slug, **kwargs})


def _csv_upload(*rows: dict):
    columns = HEADER.split(",")
    lines = [HEADER]
    for row in rows:
        lines.append(",".join(f'"{row.get(column, "")}"' for column in columns))
    upload = io.BytesIO(("\n".join(lines) + "\n").encode("utf-8"))
    upload.name = "volunteers.csv"
    return upload


@pytest.fixture
def tour(public_tournament):
    """Public on purpose: volunteer data must stay host-only even then."""
    return public_tournament


@pytest.fixture
def vocabulary(tour):
    rescue = LeagueFactory(
        tournament=tour, name="Rescue", abbrev="RES", order=1, league_type="rescue"
    )
    soccer = LeagueFactory(tournament=tour, name="Soccer", abbrev="SOC", order=2)
    return {
        "rescue": rescue,
        "soccer": soccer,
        "maze": VolunteerRoleFactory(tournament=tour, league=rescue, name="Maze Judge"),
        "timekeeper": VolunteerRoleFactory(tournament=tour, league=soccer, name="Timekeeper"),
        "event": VolunteerEventFactory(tournament=tour, name="RoboCup Bordeaux", year=2023),
    }


@pytest.fixture
def volunteer(tour):
    return VolunteerFactory(tournament=tour, first_name="Ada", last_name="Lovelace")


@pytest.mark.parametrize(
    "name", ["volunteer_list", "volunteer_create", "volunteer_import", "volunteer_setup"]
)
def test_pages_are_host_only(client_for, tour, name):
    # 403 rather than 404: the tournament itself is public, only this section is not.
    assert_access(
        client_for,
        _url(name, tour),
        anon="login",
        viewer=403,
        scorer=403,
        host=200,
        region_admin=200,
        superuser=200,
    )


@pytest.mark.parametrize("name", ["volunteer_detail", "volunteer_edit", "volunteer_delete"])
def test_per_volunteer_pages_are_host_only(client_for, tour, volunteer, name):
    assert_access(
        client_for,
        _url(name, tour, pk=volunteer.pk),
        anon="login",
        viewer=403,
        scorer=403,
        host=200,
    )


def test_setup_crud_routes_are_host_only(client_for, tour, vocabulary):
    for name, kwargs in (
        ("volunteer_role_create", {}),
        ("volunteer_role_edit", {"pk": vocabulary["maze"].pk}),
        ("volunteer_role_delete", {"pk": vocabulary["maze"].pk}),
        ("volunteer_event_edit", {"pk": vocabulary["event"].pk}),
        ("volunteer_import_template", {}),
    ):
        assert_access(client_for, _url(name, tour, **kwargs), viewer=403, scorer=403, host=200)


def test_a_private_tournament_hides_the_section_from_anonymous(client_for, tournament):
    """Private = login required: anonymous gets 404, a signed-in non-host 403."""
    url = reverse("tournament:volunteer_list", kwargs={"slug": tournament.slug})
    assert_access(client_for, url, anon=404, viewer=403)


def test_a_foreign_volunteer_pk_is_not_found(host_client, tour):
    foreign = VolunteerFactory()
    for name in ("volunteer_detail", "volunteer_edit", "volunteer_delete"):
        assert host_client.get(_url(name, tour, pk=foreign.pk)).status_code == 404


def _listed(host_client, tour, **params):
    response = host_client.get(_url("volunteer_list", tour), params)
    assert response.status_code == 200
    return list(response.context["volunteers"])


def test_list_filters_narrow_the_rows(host_client, tour, vocabulary):
    judge = VolunteerFactory(tournament=tour, first_name="Ada", last_name="Judge")
    VolunteerAssignmentFactory(volunteer=judge, role=vocabulary["maze"])
    wisher = VolunteerFactory(
        tournament=tour,
        first_name="Grace",
        last_name="Wisher",
        preferences="Anything with a stopwatch",
    )
    bystander = VolunteerFactory(tournament=tour, first_name="Alan", last_name="Bystander")

    def listed(**params):
        return set(_listed(host_client, tour, **params))

    assert listed() == {judge, wisher, bystander}
    assert listed(q="ada") == {judge}
    assert listed(q="stopwatch") == {wisher}, "the search reads the preferences text too"
    assert listed(role=vocabulary["maze"].pk) == {judge}
    assert listed(role=vocabulary["timekeeper"].pk) == set()
    assert listed(unassigned="1") == {wisher, bystander}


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


def _sport_url(sport, tour):
    return reverse(f"{sport}:volunteers", kwargs={"slug": tour.slug})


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


def _committee_client(client, tour, sport):
    committee = UserFactory()
    StaffGrant.objects.create(tournament=tour, user=committee, role=f"{sport}.committee")
    client.force_login(committee)
    return client


def test_a_committee_save_keeps_the_other_sports_roles(client, tour, vocabulary):
    volunteer = VolunteerFactory(tournament=tour, league_type="rescue", user=UserFactory())
    VolunteerAssignmentFactory(volunteer=volunteer, role=vocabulary["timekeeper"])
    StaffGrant.objects.create(tournament=tour, user=volunteer.user, role="soccer.scorekeeper")
    _committee_client(client, tour, "rescue").post(
        f"{_url('volunteer_inline_assign', tour)}?sport=rescue",
        {
            "row": [volunteer.pk],
            f"row_type_{volunteer.pk}": "rescue",
            # A forged committee role and the soccer roles left unticked: neither counts.
            f"row_roles_{volunteer.pk}": [vocabulary["maze"].pk, "rescue.committee"],
        },
    )
    assert set(volunteer.assignments.values_list("role", flat=True)) == {
        vocabulary["maze"].pk,
        vocabulary["timekeeper"].pk,
    }
    roles = set(StaffGrant.objects.filter(user=volunteer.user).values_list("role", flat=True))
    assert roles == {"soccer.scorekeeper"}


def test_a_committee_cannot_save_another_sports_volunteer(client, tour, vocabulary):
    volunteer = VolunteerFactory(tournament=tour, league_type="soccer")
    response = _committee_client(client, tour, "rescue").post(
        f"{_url('volunteer_inline_assign', tour)}?sport=rescue",
        {"row": [volunteer.pk], f"row_type_{volunteer.pk}": "rescue"},
    )
    assert response.status_code == 302
    volunteer.refresh_from_db()
    assert volunteer.league_type == "soccer"


def test_a_committee_sees_names_but_no_host_only_links(client, tour, vocabulary):
    volunteer = VolunteerFactory(tournament=tour, league_type="rescue", last_name="Lovelace")
    html = _committee_client(client, tour, "rescue").get(_sport_url("rescue", tour))
    html = html.content.decode()
    assert "Lovelace" in html
    assert _url("volunteer_detail", tour, pk=volunteer.pk) not in html
    assert _url("volunteer_create", tour) not in html


def test_a_save_from_a_sports_page_returns_to_it(host_client, tour, vocabulary):
    volunteer = VolunteerFactory(tournament=tour, league_type="rescue")
    response = host_client.post(
        f"{_url('volunteer_inline_assign', tour)}?sport=rescue",
        {"row": [volunteer.pk], f"row_type_{volunteer.pk}": "rescue", "query": "q=ada"},
    )
    assert response["Location"] == f"{_sport_url('rescue', tour)}?q=ada"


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


@pytest.mark.parametrize(
    ("stored", "posted", "expected"),
    [
        ([], ["maze"], 1),  # adding a role
        (["maze"], [], 0),  # removing the last one
    ],
)
def test_a_role_only_autosave_hands_back_refreshed_statistics(
    host_client, tour, vocabulary, stored, posted, expected
):
    volunteer = VolunteerFactory(tournament=tour)
    for name in stored:
        VolunteerAssignmentFactory(volunteer=volunteer, role=vocabulary[name])

    response = host_client.post(
        _url("volunteer_inline_assign", tour),
        {
            "row": [volunteer.pk],
            f"row_roles_{volunteer.pk}": [vocabulary[name].pk for name in posted],
        },
        headers={"x-requested-with": "fetch"},
    )
    stats = response.json()["stats"]
    maze_row = stats[stats.index("Maze Judge") :].split("</tr>")[0]
    assert f">{expected}<" in maze_row
    assert f"No role <strong>{1 - expected}</strong>" in stats


def test_the_grid_lays_out_filtered_rows_against_the_roles_that_matter(
    host_client, tour, vocabulary
):
    general = VolunteerRoleFactory(tournament=tour, league=None, name="Registration")
    onstage = LeagueFactory(
        tournament=tour, name="Dance", abbrev="OSD", order=3, league_type="onstage"
    )
    VolunteerRoleFactory(tournament=tour, league=onstage, name="Dance Judge")
    ada = VolunteerFactory(
        tournament=tour, last_name="Ada", league_type="rescue", user=UserFactory()
    )
    VolunteerAssignmentFactory(volunteer=ada, role=general)
    VolunteerAssignmentFactory(volunteer=ada, role=vocabulary["timekeeper"])
    StaffGrant.objects.create(tournament=tour, user=ada.user, role="rescue.judge")
    VolunteerFactory(tournament=tour, last_name="Fan", league_type="soccer")

    response = host_client.get(
        _url("volunteer_list", tour), {"view": "grid", "league_type": "rescue"}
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


def test_the_grid_has_no_preference_highlighting(host_client, tour, vocabulary):
    VolunteerFactory(tournament=tour, preferences="Maze judge")
    body = host_client.get(_url("volunteer_list", tour), {"view": "grid"}).content.decode()
    assert "grid-pref" not in body
    assert "grid-rank" not in body


def test_inline_save_writes_the_league_type_and_roles(host_client, tour, vocabulary):
    volunteer = VolunteerFactory(tournament=tour)
    VolunteerAssignmentFactory(volunteer=volunteer, role=vocabulary["timekeeper"])
    desk = VolunteerRoleFactory(tournament=tour, league=None, name="Desk")

    host_client.post(
        _url("volunteer_inline_assign", tour),
        {
            "row": [volunteer.pk],
            f"row_type_{volunteer.pk}": "rescue",
            # A general role goes with any league type.
            f"row_roles_{volunteer.pk}": [vocabulary["maze"].pk, desk.pk],
        },
    )
    volunteer.refresh_from_db()
    assert volunteer.league_type == "rescue"
    assert {a.role for a in volunteer.assignments.all()} == {vocabulary["maze"], desk}, (
        "the posted roles are authoritative: an unticked role is removed"
    )


def test_inline_save_back_to_not_set_clears_the_league_type(host_client, tour, vocabulary):
    volunteer = VolunteerFactory(tournament=tour, league_type="soccer")
    VolunteerAssignmentFactory(volunteer=volunteer, role=vocabulary["timekeeper"])

    host_client.post(
        _url("volunteer_inline_assign", tour),
        {"row": [volunteer.pk], f"row_type_{volunteer.pk}": ""},
    )
    volunteer.refresh_from_db()
    assert volunteer.league_type == ""
    assert volunteer.assignments.count() == 0


def test_inline_save_refuses_an_unknown_league_type(host_client, tour, vocabulary):
    volunteer = VolunteerFactory(
        tournament=tour, first_name="Ada", last_name="Lovelace", league_type="soccer"
    )
    response = host_client.post(
        _url("volunteer_inline_assign", tour),
        {"row": [volunteer.pk], f"row_type_{volunteer.pk}": "curling"},
        headers={"x-requested-with": "fetch"},
    )
    assert response.status_code == 400
    assert response.json()["message"] == "Unknown league type for Ada Lovelace."
    volunteer.refresh_from_db()
    assert volunteer.league_type == "soccer"


def test_autosave_posts_one_row_and_answers_json(host_client, tour, vocabulary):
    volunteer = VolunteerFactory(tournament=tour, first_name="Ada", last_name="Lovelace")
    response = host_client.post(
        _url("volunteer_inline_assign", tour),
        {
            "row": [volunteer.pk],
            f"row_type_{volunteer.pk}": "",
            f"row_roles_{volunteer.pk}": [vocabulary["maze"].pk],
        },
        headers={"x-requested-with": "fetch"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert (payload["ok"], payload["message"]) == (True, "Saved Ada Lovelace.")
    assert [a.role for a in volunteer.assignments.all()] == [vocabulary["maze"]]


def test_autosave_reports_an_unknown_row_as_an_error(host_client, tour):
    response = host_client.post(
        _url("volunteer_inline_assign", tour),
        {"row": ["999999"]},
        headers={"x-requested-with": "fetch"},
    )
    assert response.status_code == 400
    payload = response.json()
    assert (payload["ok"], payload["message"]) == (False, "Nothing to save.")


def test_inline_save_answers_a_database_conflict_as_json(host_client, tour, monkeypatch):
    volunteer = VolunteerFactory(tournament=tour)

    def collide(*args, **kwargs):
        raise IntegrityError("duplicate")

    monkeypatch.setattr("core.views.volunteer.assign_roles", collide)
    response = host_client.post(
        _url("volunteer_inline_assign", tour),
        {"row": [volunteer.pk]},
        headers={"x-requested-with": "fetch"},
    )
    assert response.status_code == 400
    assert response.json()["ok"] is False


def test_the_list_posts_back_the_staff_roles_each_row_shows(host_client, tour, vocabulary):
    judge = VolunteerFactory(tournament=tour, user=UserFactory())
    StaffGrant.objects.create(tournament=tour, user=judge.user, role="rescue.judge")

    for params in ({}, {"view": "grid"}):
        body = host_client.get(_url("volunteer_list", tour), params).content.decode()
        assert f'name="shown_{judge.pk}" value="rescue.judge"' in body


def test_the_table_hides_the_id_column(host_client, tour):
    VolunteerFactory(tournament=tour, external_id="77")
    body = host_client.get(_url("volunteer_list", tour)).content.decode()
    assert '<th scope="col">ID</th>' not in body
    assert ">77<" not in body


def test_a_new_volunteer_form_suggests_the_next_free_id(host_client, tour):
    VolunteerFactory(tournament=tour, external_id="7")
    VolunteerFactory(tournament=tour, external_id="not-a-number")
    form = host_client.get(_url("volunteer_create", tour)).context["form"]
    assert form.fields["external_id"].initial == "8"


def test_the_edit_form_keeps_the_stored_id(host_client, tour):
    volunteer = VolunteerFactory(tournament=tour, external_id="3")
    form = host_client.get(_url("volunteer_edit", tour, pk=volunteer.pk)).context["form"]
    assert not form.fields["external_id"].initial, "no suggestion overrides a stored id"
    assert form.initial["external_id"] == "3"


def test_inline_save_leaves_rows_that_were_not_shown(host_client, tour, vocabulary):
    shown = VolunteerFactory(tournament=tour)
    hidden = VolunteerFactory(tournament=tour, league_type="soccer")
    VolunteerAssignmentFactory(volunteer=hidden, role=vocabulary["timekeeper"])

    host_client.post(
        _url("volunteer_inline_assign", tour),
        {"row": [shown.pk], f"row_type_{shown.pk}": "rescue"},
    )
    hidden.refresh_from_db()
    assert hidden.league_type == "soccer"
    assert hidden.assignments.count() == 1


def test_inline_save_ignores_foreign_rows_and_roles(host_client, tour, vocabulary):
    foreign = VolunteerFactory()
    foreign_role = VolunteerRoleFactory()
    volunteer = VolunteerFactory(tournament=tour)

    host_client.post(
        _url("volunteer_inline_assign", tour),
        {
            "row": [volunteer.pk, foreign.pk],
            f"row_roles_{volunteer.pk}": [foreign_role.pk],
            f"row_roles_{foreign.pk}": [vocabulary["maze"].pk],
        },
    )
    assert volunteer.assignments.count() == 0
    assert foreign.assignments.count() == 0


def test_saving_an_edit_returns_to_the_page_that_linked_it(host_client, tour, vocabulary):
    volunteer = VolunteerFactory(tournament=tour, email="ada@example.org")
    back = f"{_url('volunteer_list', tour)}?league_type=rescue"
    response = host_client.post(
        f"{_url('volunteer_edit', tour, pk=volunteer.pk)}?next={quote(back)}",
        {
            "first_name": "Ada",
            "last_name": "Lovelace",
            "email": "ada@example.org",
            "notes": "",
        },
    )
    assert response.status_code == 302
    assert response["Location"] == back


def test_the_list_links_edit_back_to_itself(host_client, tour, vocabulary):
    VolunteerFactory(tournament=tour, league_type="rescue")
    url = f"{_url('volunteer_list', tour)}?league_type=rescue"
    body = host_client.get(url).content.decode()
    assert f"next={quote(url, safe='/')}" in body


def test_inline_save_is_host_only(client_for, tour, vocabulary):
    volunteer = VolunteerFactory(tournament=tour)
    payload = {"row": [volunteer.pk], f"row_type_{volunteer.pk}": "rescue"}
    for role, expected in (("viewer", 403), ("scorer", 403), ("host", 302)):
        response = client_for(role).post(_url("volunteer_inline_assign", tour), payload)
        assert response.status_code == expected, role


def test_garbage_filter_values_do_not_break_the_page(host_client, tour):
    response = host_client.get(_url("volunteer_list", tour), {"role": "abc", "league_type": "?"})
    assert response.status_code == 200
    assert response.context["filters"]["role"] == ""


def test_create_writes_profile_preferences_and_assignments(host_client, tour, vocabulary):
    response = host_client.post(
        _url("volunteer_create", tour),
        {
            "first_name": "Ada",
            "last_name": "Lovelace",
            "email": "ada@example.org",
            "gender": "female",
            "age": "31",
            "country": "GB",
            "english_proficiency": "native",
            "notes": "",
            "preferences": "Maze judge, else referee",
            "league_type": "rescue",
            "experience": [vocabulary["event"].pk],
            "assigned_roles": [vocabulary["maze"].pk],
        },
    )
    assert response.status_code == 302
    volunteer = Volunteer.objects.get(email="ada@example.org")
    assert volunteer.gender == "female"
    assert volunteer.age == 31
    assert volunteer.league_type == "rescue"
    assert volunteer.preferences == "Maze judge, else referee"
    assert [a.role.name for a in volunteer.assignments.all()] == ["Maze Judge"]
    assert list(volunteer.experience.all()) == [vocabulary["event"]]


def test_creating_a_role_across_leagues_returns_to_setup(host_client, tour, vocabulary):
    response = host_client.post(
        _url("volunteer_role_create", tour),
        {
            "name": "Judge",
            "position": 1,
            "leagues": [vocabulary["rescue"].pk, vocabulary["soccer"].pk],
        },
        follow=True,
    )
    assert response.redirect_chain[-1][0] == _url("volunteer_setup", tour)
    assert "Created RES Judge, SOC Judge." in str(next(iter(response.context["messages"])))
    assert set(
        VolunteerRole.objects.filter(tournament=tour, name="Judge").values_list(
            "league__abbrev", flat=True
        )
    ) == {"RES", "SOC"}


def test_deleting_a_custom_role_drops_its_assignments(host_client, tour, vocabulary):
    volunteer = VolunteerFactory(tournament=tour)
    VolunteerAssignmentFactory(volunteer=volunteer, role=vocabulary["maze"])

    url = _url("volunteer_role_delete", tour, pk=vocabulary["maze"].pk)
    assert "assignment(s)" in host_client.get(url).context["confirm_warning"]
    assert host_client.post(url).status_code == 302
    assert not VolunteerRole.objects.filter(pk=vocabulary["maze"].pk).exists()
    assert volunteer.assignments.count() == 0


def test_upload_with_row_errors_previews_without_stashing(host_client, tour):
    upload = _csv_upload({"first_name": "Bad", "last_name": "Row", "gender": "alien"})
    response = host_client.post(_url("volunteer_import", tour), {"csv_file": upload})
    assert response.status_code == 200
    assert response.context["has_errors"] is True
    assert response.context["summary"]["error"] == 1

    confirm = host_client.post(_url("volunteer_import_confirm", tour), follow=True)
    assert Volunteer.objects.count() == 0
    assert "session expired" in str(next(iter(confirm.context["messages"])))


def _bad_header_upload():
    upload = io.BytesIO(b"nonsense\nvalue\n")
    upload.name = "volunteers.csv"
    return upload


@pytest.mark.parametrize(
    "failing_upload",
    [
        lambda: _csv_upload({"first_name": "Bad", "last_name": "Row", "gender": "alien"}),
        _bad_header_upload,
    ],
    ids=["row-errors", "whole-file-errors"],
)
def test_a_failing_upload_discards_the_stash_of_the_earlier_clean_one(
    host_client, tour, failing_upload
):
    clean = _csv_upload({"first_name": "Ada", "last_name": "Lovelace"})
    host_client.post(_url("volunteer_import", tour), {"csv_file": clean})
    host_client.post(_url("volunteer_import", tour), {"csv_file": failing_upload()})

    confirm = host_client.post(_url("volunteer_import_confirm", tour), follow=True)
    assert Volunteer.objects.count() == 0
    assert "session expired" in str(next(iter(confirm.context["messages"])))


def test_import_creates_and_updates_in_one_pass(host_client, tour, vocabulary):
    existing = VolunteerFactory(
        tournament=tour,
        first_name="Ada",
        last_name="Lovelace",
        email="ada@example.org",
        age=31,
        country="GB",
    )
    existing.preferences = "Keep me"
    existing.save()

    upload = _csv_upload(
        {
            "first_name": "Grace",
            "last_name": "Hopper",
            "email": "grace@example.org",
            "gender": "female",
            "age": "45",
            "country": "US",
            "english_proficiency": "native",
            "experience": "RoboCup Bordeaux (2023)",
            "preferences": "Anything outdoors",
            "assigned_roles": "Rescue · Maze Judge",
        },
        {"first_name": "Ada", "last_name": "L", "email": "ada@example.org", "age": "32"},
    )
    preview = host_client.post(_url("volunteer_import", tour), {"csv_file": upload})
    assert preview.context["summary"] == {
        "create": 1,
        "update": 1,
        "error": 0,
        "new_roles": 0,
    }

    response = host_client.post(_url("volunteer_import_confirm", tour), follow=True)
    assert "1 created, 1 updated" in str(next(iter(response.context["messages"])))

    grace = Volunteer.objects.get(email="grace@example.org")
    assert grace.preferences == "Anything outdoors"
    assert [a.role.name for a in grace.assignments.all()] == ["Maze Judge"]
    assert list(grace.experience.all()) == [vocabulary["event"]]

    existing.refresh_from_db()
    assert existing.age == 32, "a filled cell updates"
    assert existing.last_name == "L"
    assert existing.country.code == "GB", "a blank cell leaves the stored value alone"
    assert existing.preferences == "Keep me", "a blank preferences cell leaves it alone"


def test_a_re_import_never_touches_the_assignments_made_here(host_client, tour, vocabulary):
    """Who works where is decided in the scoreboard; the registration export must not undo it."""
    existing = VolunteerFactory(
        tournament=tour,
        external_id="42",
        email="ada@example.org",
        league_type="soccer",
    )
    VolunteerAssignmentFactory(volunteer=existing, role=vocabulary["timekeeper"])

    upload = _csv_upload(
        {
            "id": "42",
            "first_name": "Ada",
            "last_name": "Lovelace",
            "email": "ada@example.org",
            "assigned_roles": "Rescue · Maze Judge",
        }
    )
    host_client.post(_url("volunteer_import", tour), {"csv_file": upload})
    host_client.post(_url("volunteer_import_confirm", tour))

    existing.refresh_from_db()
    assert existing.last_name == "Lovelace", "profile cells still update"
    assert existing.league_type == "soccer"
    assert [a.role for a in existing.assignments.all()] == [vocabulary["timekeeper"]]


def test_import_creates_the_roles_the_file_names(host_client, tour, vocabulary):
    upload = _csv_upload(
        {
            "first_name": "Grace",
            "last_name": "Hopper",
            "email": "grace@example.org",
            "assigned_roles": "Rescue · Ramp Judge;Runner",
        }
    )
    preview = host_client.post(_url("volunteer_import", tour), {"csv_file": upload})
    assert preview.context["summary"]["new_roles"] == 2
    assert b"will be created" in preview.content

    response = host_client.post(_url("volunteer_import_confirm", tour), follow=True)
    assert "2 new role(s) created" in str(next(iter(response.context["messages"])))

    ramp = VolunteerRole.objects.get(tournament=tour, name="Ramp Judge")
    runner = VolunteerRole.objects.get(tournament=tour, name="Runner")
    assert ramp.league == vocabulary["rescue"]
    assert runner.league is None, "an unqualified role becomes a general role"

    grace = Volunteer.objects.get(email="grace@example.org")
    assert {a.role for a in grace.assignments.all()} == {ramp, runner}


def test_reimporting_the_same_new_role_does_not_duplicate_it(host_client, tour, vocabulary):
    for email in ("a@example.org", "b@example.org"):
        upload = _csv_upload(
            {"first_name": "A", "last_name": email[0], "email": email, "assigned_roles": "Runner"}
        )
        host_client.post(_url("volunteer_import", tour), {"csv_file": upload})
        host_client.post(_url("volunteer_import_confirm", tour))
    assert VolunteerRole.objects.filter(tournament=tour, name="Runner").count() == 1


def test_unknown_league_blocks_the_import(host_client, tour, vocabulary):
    upload = _csv_upload(
        {"first_name": "A", "last_name": "B", "assigned_roles": "Curling · Sweeper"}
    )
    preview = host_client.post(_url("volunteer_import", tour), {"csv_file": upload})
    assert preview.context["has_errors"] is True
    assert VolunteerRole.objects.filter(tournament=tour).count() == 2


def test_the_csv_template_downloads_as_a_file(host_client, tour, vocabulary):
    response = host_client.get(_url("volunteer_import_template", tour))
    assert response.status_code == 200
    assert response["Content-Type"] == "text/csv"
    assert "volunteers-template.csv" in response["Content-Disposition"]
    body = response.content.decode("utf-8")
    assert body.splitlines()[0] == HEADER
    assert "Rescue" in body, "the example row uses this tournament's own leagues"


def test_confirming_twice_imports_once(host_client, tour):
    upload = _csv_upload(
        {"first_name": "Grace", "last_name": "Hopper", "email": "grace@example.org"}
    )
    host_client.post(_url("volunteer_import", tour), {"csv_file": upload})
    host_client.post(_url("volunteer_import_confirm", tour))
    second = host_client.post(_url("volunteer_import_confirm", tour), follow=True)
    assert Volunteer.objects.count() == 1
    assert "session expired" in str(list(second.context["messages"])[-1])


def test_import_rolls_back_everything_when_a_row_dies(host_client, tour, monkeypatch):
    """A row that fails validation at write time must not leave half an import behind."""
    upload = _csv_upload(
        {"first_name": "Grace", "last_name": "Hopper", "email": "grace@example.org"},
        {"first_name": "Alan", "last_name": "Turing", "email": "alan@example.org"},
    )
    host_client.post(_url("volunteer_import", tour), {"csv_file": upload})

    from core.views import volunteer as volunteer_views

    original = volunteer_views.VolunteerImportConfirmView.apply_row

    def explode(self, row):
        if row["data"]["email"] == "alan@example.org":
            raise Volunteer.DoesNotExist
        return original(self, row)

    monkeypatch.setattr(volunteer_views.VolunteerImportConfirmView, "apply_row", explode)
    response = host_client.post(_url("volunteer_import_confirm", tour), follow=True)
    assert Volunteer.objects.count() == 0
    assert "deleted after preview" in str(next(iter(response.context["messages"])))


def test_sidebar_shows_volunteers_only_to_managers(client_for, tour):
    host_page = client_for("host").get(_url("dashboard", tour))
    assert b"Volunteers" in host_page.content
    scorer_page = client_for("scorer").get(_url("dashboard", tour))
    assert b"Volunteers" not in scorer_page.content
