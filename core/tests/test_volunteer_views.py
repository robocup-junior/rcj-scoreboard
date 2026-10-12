import io
from urllib.parse import quote

import pytest
from django.urls import reverse

from core.csv_import_volunteer import COLUMN_ORDER
from core.models import Volunteer, VolunteerRole
from core.tests.factories import (
    LeagueFactory,
    VolunteerAssignmentFactory,
    VolunteerEventFactory,
    VolunteerFactory,
    VolunteerLeaguePreferenceFactory,
    VolunteerRoleFactory,
    VolunteerRolePreferenceFactory,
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
        "referee": VolunteerRoleFactory(tournament=tour, league=soccer, name="Referee"),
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
        editor=403,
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
        editor=403,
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
        assert_access(client_for, _url(name, tour, **kwargs), viewer=403, editor=403, host=200)


def test_a_private_tournament_hides_the_section_entirely(client_for, tournament):
    """On a private tournament a non-member must not even learn the URL exists."""
    url = reverse("tournament:volunteer_list", kwargs={"slug": tournament.slug})
    assert client_for("viewer").get(url).status_code == 404


def test_a_foreign_volunteer_pk_is_not_found(host_client, tour):
    foreign = VolunteerFactory()
    for name in ("volunteer_detail", "volunteer_edit", "volunteer_delete"):
        assert host_client.get(_url(name, tour, pk=foreign.pk)).status_code == 404


def test_list_filters_narrow_the_rows(host_client, tour, vocabulary):
    judge = VolunteerFactory(tournament=tour, first_name="Ada", last_name="Judge")
    VolunteerAssignmentFactory(volunteer=judge, role=vocabulary["maze"])
    wisher = VolunteerFactory(tournament=tour, first_name="Grace", last_name="Wisher")
    VolunteerLeaguePreferenceFactory(volunteer=wisher, league=vocabulary["soccer"], rank=1)
    VolunteerRolePreferenceFactory(volunteer=wisher, role=vocabulary["referee"])
    bystander = VolunteerFactory(tournament=tour, first_name="Alan", last_name="Bystander")

    def listed(**params):
        response = host_client.get(_url("volunteer_list", tour), params)
        assert response.status_code == 200
        return set(response.context["volunteers"])

    assert listed() == {judge, wisher, bystander}
    assert listed(q="ada") == {judge}
    # The role filter asks who *wants* the role, not who already holds it.
    assert listed(role=vocabulary["referee"].pk) == {wisher}
    assert listed(role=vocabulary["maze"].pk) == set(), "an assignment is not a wish"
    # A league matches both the people who asked for it and the people assigned inside it.
    assert listed(league=vocabulary["rescue"].pk) == {judge}
    assert listed(league=vocabulary["soccer"].pk) == {wisher}


def test_the_list_shows_which_sub_league_a_preferred_role_belongs_to(host_client, tour, vocabulary):
    volunteer = VolunteerFactory(tournament=tour)
    VolunteerRolePreferenceFactory(volunteer=volunteer, role=vocabulary["maze"])
    desk = VolunteerRoleFactory(tournament=tour, league=None, name="Desk")
    VolunteerRolePreferenceFactory(volunteer=volunteer, role=desk)

    body = host_client.get(_url("volunteer_list", tour)).content.decode()
    assert ">RES</span>\n            Maze Judge" in body.replace("\r", "")
    assert ">general</span>" in body


def test_the_list_counts_assignments_per_sub_league_and_role(host_client, tour, vocabulary):
    placed = VolunteerFactory(tournament=tour, assigned_league=vocabulary["rescue"])
    VolunteerAssignmentFactory(volunteer=placed, role=vocabulary["maze"])
    also_placed = VolunteerFactory(tournament=tour, assigned_league=vocabulary["rescue"])
    VolunteerAssignmentFactory(volunteer=also_placed, role=vocabulary["maze"])
    VolunteerFactory(tournament=tour)  # neither league nor role
    desk = VolunteerRoleFactory(tournament=tour, league=None, name="Desk")

    ctx = host_client.get(_url("volunteer_list", tour)).context
    groups = {group["label"]: group for group in ctx["stats_groups"]}
    assert list(groups) == ["RES · Rescue", "SOC · Soccer", "General roles"]
    assert [(r["name"], r["volunteer_count"]) for r in groups["RES · Rescue"]["roles"]] == [
        ("Maze Judge", 2)
    ]
    assert [(r["name"], r["volunteer_count"]) for r in groups["SOC · Soccer"]["roles"]] == [
        ("Referee", 0)
    ]
    assert [r["name"] for r in groups["General roles"]["roles"]] == [desk.name]


def _role_counts(groups) -> dict:
    return {
        (group["label"], role["name"]): role["volunteer_count"]
        for group in groups
        for role in group["roles"]
    }


def test_the_statistics_ignore_the_filters(host_client, tour, vocabulary):
    """Filtering to one league must not hide how much of the rest is still unstaffed."""
    placed = VolunteerFactory(tournament=tour, assigned_league=vocabulary["rescue"])
    VolunteerAssignmentFactory(volunteer=placed, role=vocabulary["maze"])
    soccer = VolunteerFactory(tournament=tour, assigned_league=vocabulary["soccer"])
    VolunteerAssignmentFactory(volunteer=soccer, role=vocabulary["referee"])

    ctx = host_client.get(_url("volunteer_list", tour), {"league": vocabulary["rescue"].pk}).context
    assert len(ctx["volunteers"]) == 1
    assert _role_counts(ctx["stats_groups"]) == {
        ("RES · Rescue", "Maze Judge"): 1,
        ("SOC · Soccer", "Referee"): 1,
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
    """Changing just the role, league untouched, must still move the counts."""
    volunteer = VolunteerFactory(tournament=tour, assigned_league=vocabulary["rescue"])
    for name in stored:
        VolunteerAssignmentFactory(volunteer=volunteer, role=vocabulary[name])

    response = host_client.post(
        _url("volunteer_inline_assign", tour),
        {
            "row": [volunteer.pk],
            f"row_league_{volunteer.pk}": vocabulary["rescue"].pk,
            f"row_roles_{volunteer.pk}": [vocabulary[name].pk for name in posted],
        },
        headers={"x-requested-with": "fetch"},
    )
    stats = response.json()["stats"]
    maze_row = stats[stats.index("Maze Judge") :].split("</tr>")[0]
    assert f">{expected}<" in maze_row
    assert "Assigned to this sub-league" not in stats


def test_the_unassigned_filter_wants_neither_a_sub_league_nor_a_role(host_client, tour, vocabulary):
    todo = VolunteerFactory(tournament=tour, last_name="Todo")
    placed = VolunteerFactory(
        tournament=tour, last_name="Placed", assigned_league=vocabulary["rescue"]
    )
    with_role = VolunteerFactory(tournament=tour, last_name="Roled")
    VolunteerAssignmentFactory(volunteer=with_role, role=vocabulary["maze"])

    response = host_client.get(_url("volunteer_list", tour), {"unassigned": "1"})
    assert set(response.context["volunteers"]) == {todo}

    assert set(
        host_client.get(_url("volunteer_list", tour), {"unassigned": "0"}).context["volunteers"]
    ) == {todo, placed, with_role}


def test_the_list_is_presorted_by_the_first_choice_league_type(host_client, tour, vocabulary):
    def volunteer(last_name, league=None, rank=1):
        person = VolunteerFactory(tournament=tour, first_name="X", last_name=last_name)
        if league is not None:
            VolunteerLeaguePreferenceFactory(volunteer=person, league=league, rank=rank)
        return person

    unsorted = volunteer("Zulu")
    soccer_first = volunteer("Alpha", vocabulary["soccer"])
    rescue_first = volunteer("Bravo", vocabulary["rescue"])
    # Second choices must not decide the league type.
    rescue_then_soccer = volunteer("Charlie", vocabulary["rescue"])
    VolunteerLeaguePreferenceFactory(
        volunteer=rescue_then_soccer, league=vocabulary["soccer"], rank=2
    )

    rows = list(host_client.get(_url("volunteer_list", tour)).context["volunteers"])
    assert rows == [rescue_first, rescue_then_soccer, soccer_first, unsorted], (
        "rescue before soccer, both before the volunteers with no first choice"
    )


def test_the_league_type_filter_targets_the_first_league_choice(host_client, tour, vocabulary):
    soccer_person = VolunteerFactory(tournament=tour, last_name="Soccerly")
    VolunteerLeaguePreferenceFactory(volunteer=soccer_person, league=vocabulary["soccer"], rank=1)
    rescue_person = VolunteerFactory(tournament=tour, last_name="Rescuely")
    VolunteerLeaguePreferenceFactory(volunteer=rescue_person, league=vocabulary["rescue"], rank=1)
    VolunteerLeaguePreferenceFactory(volunteer=rescue_person, league=vocabulary["soccer"], rank=2)
    undecided = VolunteerFactory(tournament=tour, last_name="Undecided")

    def listed(**params):
        return set(host_client.get(_url("volunteer_list", tour), params).context["volunteers"])

    assert listed(league_type="soccer") == {soccer_person}
    assert listed(league_type="rescue") == {rescue_person}
    assert listed(league_type="none") == {undecided}
    assert listed(league_type="") == {soccer_person, rescue_person, undecided}
    assert listed(league_type="nonsense") == {soccer_person, rescue_person, undecided}


def test_the_grid_lays_out_filtered_rows_against_every_league_and_role(
    host_client, tour, vocabulary
):
    general = VolunteerRoleFactory(tournament=tour, league=None, name="Registration")
    ada = VolunteerFactory(tournament=tour, last_name="Ada", assigned_league=vocabulary["rescue"])
    VolunteerLeaguePreferenceFactory(volunteer=ada, league=vocabulary["rescue"], rank=1)
    VolunteerLeaguePreferenceFactory(volunteer=ada, league=vocabulary["soccer"], rank=2)
    VolunteerRolePreferenceFactory(volunteer=ada, role=vocabulary["referee"])
    VolunteerAssignmentFactory(volunteer=ada, role=vocabulary["maze"])
    soccer_fan = VolunteerFactory(tournament=tour, last_name="Fan")
    VolunteerLeaguePreferenceFactory(volunteer=soccer_fan, league=vocabulary["soccer"], rank=1)

    response = host_client.get(
        _url("volunteer_list", tour), {"view": "grid", "league_type": "rescue"}
    )

    assert list(response.context["volunteers"]) == [ada], "the filters narrow the grid too"
    groups = response.context["grid_groups"]
    assert [(g["league"], g["roles"]) for g in groups] == [
        (None, [general]),
        (vocabulary["rescue"], [vocabulary["maze"]]),
        (vocabulary["soccer"], [vocabulary["referee"]]),
    ]
    cells = [
        (c["kind"], c["pk"], c["checked"], c.get("rank"), c.get("preferred"))
        for c in response.context["volunteers"][0].grid_cells
    ]
    assert cells == [
        ("role", general.pk, False, None, False),
        ("league", vocabulary["rescue"].pk, True, 1, None),
        ("role", vocabulary["maze"].pk, True, None, False),
        ("league", vocabulary["soccer"].pk, False, 2, None),
        ("role", vocabulary["referee"].pk, False, None, True),
    ]
    assert response.context["layout_queries"] == {
        "table": "league_type=rescue",
        "grid": "league_type=rescue&view=grid",
    }, "switching layout keeps the filters"


def test_inline_save_refuses_two_sub_leagues_for_one_row(host_client, tour, vocabulary):
    volunteer = VolunteerFactory(
        tournament=tour,
        first_name="Ada",
        last_name="Lovelace",
        assigned_league=vocabulary["soccer"],
    )
    response = host_client.post(
        _url("volunteer_inline_assign", tour),
        {
            "row": [volunteer.pk],
            f"row_league_{volunteer.pk}": [vocabulary["rescue"].pk, vocabulary["soccer"].pk],
        },
        headers={"x-requested-with": "fetch"},
    )
    assert response.status_code == 400
    assert response.json()["message"] == "Pick one sub-league at most for Ada Lovelace."
    volunteer.refresh_from_db()
    assert volunteer.assigned_league == vocabulary["soccer"]


def test_the_list_shows_ranked_leagues_and_preferred_roles(host_client, tour, vocabulary):
    volunteer = VolunteerFactory(tournament=tour, first_name="Ada", last_name="Lovelace")
    VolunteerLeaguePreferenceFactory(volunteer=volunteer, league=vocabulary["soccer"], rank=1)
    VolunteerLeaguePreferenceFactory(volunteer=volunteer, league=vocabulary["rescue"], rank=2)
    VolunteerRolePreferenceFactory(volunteer=volunteer, role=vocabulary["maze"])

    body = host_client.get(_url("volunteer_list", tour)).content.decode()
    assert "Sub-league choices" in body
    assert "Preferred roles" in body
    assert "1.</span> SOC" in body
    assert "2.</span> RES" in body
    # Role wishes are an unranked set, so no number in front of them.
    assert "Maze Judge" in body


def test_inline_save_writes_the_row_selects(host_client, tour, vocabulary):
    volunteer = VolunteerFactory(tournament=tour)
    VolunteerAssignmentFactory(volunteer=volunteer, role=vocabulary["referee"])

    host_client.post(
        _url("volunteer_inline_assign", tour),
        {
            "row": [volunteer.pk],
            f"row_league_{volunteer.pk}": vocabulary["rescue"].pk,
            f"row_roles_{volunteer.pk}": [vocabulary["maze"].pk],
        },
    )
    volunteer.refresh_from_db()
    assert volunteer.assigned_league == vocabulary["rescue"]
    assert [a.role for a in volunteer.assignments.all()] == [vocabulary["maze"]], (
        "the row select is authoritative: an unselected role is removed"
    )


def test_inline_save_clears_a_row_when_its_selects_are_emptied(host_client, tour, vocabulary):
    volunteer = VolunteerFactory(tournament=tour, assigned_league=vocabulary["soccer"])
    VolunteerAssignmentFactory(volunteer=volunteer, role=vocabulary["referee"])

    host_client.post(
        _url("volunteer_inline_assign", tour),
        {"row": [volunteer.pk], f"row_league_{volunteer.pk}": ""},
    )
    volunteer.refresh_from_db()
    assert volunteer.assigned_league is None
    assert volunteer.assignments.count() == 0


def test_autosave_posts_one_row_and_answers_json(host_client, tour, vocabulary):
    volunteer = VolunteerFactory(tournament=tour, first_name="Ada", last_name="Lovelace")
    response = host_client.post(
        _url("volunteer_inline_assign", tour),
        {
            "row": [volunteer.pk],
            f"row_league_{volunteer.pk}": vocabulary["rescue"].pk,
            f"row_roles_{volunteer.pk}": [vocabulary["maze"].pk],
        },
        headers={"x-requested-with": "fetch"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert (payload["ok"], payload["message"]) == (True, "Saved Ada Lovelace.")
    volunteer.refresh_from_db()
    assert volunteer.assigned_league == vocabulary["rescue"]
    assert [a.role for a in volunteer.assignments.all()] == [vocabulary["maze"]]


def test_autosave_can_remove_every_assigned_role(host_client, tour, vocabulary):
    volunteer = VolunteerFactory(tournament=tour, assigned_league=vocabulary["rescue"])
    VolunteerAssignmentFactory(volunteer=volunteer, role=vocabulary["maze"])

    response = host_client.post(
        _url("volunteer_inline_assign", tour),
        {"row": [volunteer.pk], f"row_league_{volunteer.pk}": vocabulary["rescue"].pk},
        headers={"x-requested-with": "fetch"},
    )
    assert response.json()["ok"] is True
    volunteer.refresh_from_db()
    assert volunteer.assignments.count() == 0
    assert volunteer.assigned_league == vocabulary["rescue"], "only the roles were cleared"


def test_autosave_reports_an_unknown_row_as_an_error(host_client, tour):
    response = host_client.post(
        _url("volunteer_inline_assign", tour),
        {"row": ["999999"]},
        headers={"x-requested-with": "fetch"},
    )
    assert response.status_code == 400
    payload = response.json()
    assert (payload["ok"], payload["message"]) == (False, "Nothing to save.")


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
    hidden = VolunteerFactory(tournament=tour, assigned_league=vocabulary["soccer"])
    VolunteerAssignmentFactory(volunteer=hidden, role=vocabulary["referee"])

    host_client.post(
        _url("volunteer_inline_assign", tour),
        {"row": [shown.pk], f"row_league_{shown.pk}": vocabulary["rescue"].pk},
    )
    hidden.refresh_from_db()
    assert hidden.assigned_league == vocabulary["soccer"]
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
    back = f"{_url('volunteer_list', tour)}?league={vocabulary['rescue'].pk}"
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
    VolunteerFactory(tournament=tour, assigned_league=vocabulary["rescue"])
    url = f"{_url('volunteer_list', tour)}?league={vocabulary['rescue'].pk}"
    body = host_client.get(url).content.decode()
    assert f"next={quote(url, safe='/')}" in body


def test_inline_save_is_host_only(client_for, tour, vocabulary):
    volunteer = VolunteerFactory(tournament=tour)
    payload = {"row": [volunteer.pk], f"row_league_{volunteer.pk}": vocabulary["rescue"].pk}
    for role, expected in (("viewer", 403), ("editor", 403), ("host", 302)):
        response = client_for(role).post(_url("volunteer_inline_assign", tour), payload)
        assert response.status_code == expected, role


def test_garbage_filter_values_do_not_break_the_page(host_client, tour):
    response = host_client.get(_url("volunteer_list", tour), {"role": "abc", "league": ""})
    assert response.status_code == 200
    assert response.context["filters"]["role"] is None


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
            "experience": [vocabulary["event"].pk],
            "assigned_roles": [vocabulary["maze"].pk],
            "league_choice_1": vocabulary["rescue"].pk,
            "league_choice_2": vocabulary["soccer"].pk,
            "role_preferences": [vocabulary["referee"].pk, vocabulary["maze"].pk],
        },
    )
    assert response.status_code == 302
    volunteer = Volunteer.objects.get(email="ada@example.org")
    assert volunteer.gender == "female"
    assert volunteer.age == 31
    assert [(p.rank, p.league.name) for p in volunteer.league_preferences.all()] == [
        (1, "Rescue"),
        (2, "Soccer"),
    ]
    assert [a.role.name for a in volunteer.assignments.all()] == ["Maze Judge"]
    assert list(volunteer.experience.all()) == [vocabulary["event"]]
    assert {p.role for p in volunteer.role_preferences.all()} == {
        vocabulary["referee"],
        vocabulary["maze"],
    }


def test_deleting_a_role_drops_its_preferences_and_assignments(host_client, tour, vocabulary):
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


def test_import_creates_and_updates_in_one_pass(host_client, tour, vocabulary):
    existing = VolunteerFactory(
        tournament=tour,
        first_name="Ada",
        last_name="Lovelace",
        email="ada@example.org",
        age=31,
        country="GB",
    )
    VolunteerLeaguePreferenceFactory(volunteer=existing, league=vocabulary["rescue"], rank=1)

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
            "league_preferences": "Soccer;Rescue",
            "role_preferences": "Soccer · Referee",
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
    assert [(p.rank, p.league.name) for p in grace.league_preferences.all()] == [
        (1, "Soccer"),
        (2, "Rescue"),
    ]
    assert [a.role.name for a in grace.assignments.all()] == ["Maze Judge"]
    assert list(grace.experience.all()) == [vocabulary["event"]]

    existing.refresh_from_db()
    assert existing.age == 32, "a filled cell updates"
    assert existing.last_name == "L"
    assert existing.country.code == "GB", "a blank cell leaves the stored value alone"
    assert existing.league_preferences.count() == 1, "a blank list cell leaves rows alone"


def test_a_re_import_never_touches_the_assignments_made_here(host_client, tour, vocabulary):
    """Who works where is decided in the scoreboard; the registration export must not undo it."""
    existing = VolunteerFactory(
        tournament=tour,
        external_id="42",
        email="ada@example.org",
        assigned_league=vocabulary["soccer"],
    )
    VolunteerAssignmentFactory(volunteer=existing, role=vocabulary["referee"])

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
    assert existing.assigned_league == vocabulary["soccer"]
    assert [a.role for a in existing.assignments.all()] == [vocabulary["referee"]]


def test_import_creates_the_roles_the_file_names(host_client, tour, vocabulary):
    upload = _csv_upload(
        {
            "first_name": "Grace",
            "last_name": "Hopper",
            "email": "grace@example.org",
            "role_preferences": "Rescue · Ramp Judge",
            "assigned_roles": "Runner",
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
    assert [p.role for p in grace.role_preferences.all()] == [ramp]
    assert [a.role for a in grace.assignments.all()] == [runner]


def test_reimporting_the_same_new_role_does_not_duplicate_it(host_client, tour, vocabulary):
    for email in ("a@example.org", "b@example.org"):
        upload = _csv_upload(
            {"first_name": "A", "last_name": email[0], "email": email, "assigned_roles": "Runner"}
        )
        host_client.post(_url("volunteer_import", tour), {"csv_file": upload})
        host_client.post(_url("volunteer_import_confirm", tour))
    assert VolunteerRole.objects.filter(tournament=tour, name="Runner").count() == 1


def test_unknown_league_blocks_the_import(host_client, tour, vocabulary):
    upload = _csv_upload({"first_name": "A", "last_name": "B", "league_preferences": "Curling"})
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
    editor_page = client_for("editor").get(_url("dashboard", tour))
    assert b"Volunteers" not in editor_page.content
