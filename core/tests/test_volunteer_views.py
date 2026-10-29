from urllib.parse import quote

import pytest
from django.urls import reverse

from core.models import StaffGrant, Volunteer, VolunteerRole
from core.roles import ROLES
from core.tests.factories import (
    LeagueFactory,
    StaffGrantFactory,
    UserFactory,
    VolunteerAssignmentFactory,
    VolunteerFactory,
    VolunteerRoleFactory,
    volunteer_csv,
)
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _public_tournament(public_tournament):
    """Public on purpose: volunteer data must stay host-only even then."""


def _url(name, tour, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tour.slug, **kwargs})


def _upload(host_client, tournament, *rows):
    """Preview a file; the response carries the preview's context."""
    return host_client.post(
        _url("volunteer_import", tournament), {"csv_file": volunteer_csv(*rows)}
    )


def _confirm(host_client, tournament):
    return host_client.post(_url("volunteer_import_confirm", tournament), follow=True)


def test_a_foreign_volunteer_pk_is_not_found(host_client, tournament):
    foreign = VolunteerFactory()
    for name in ("volunteer_detail", "volunteer_edit", "volunteer_delete"):
        assert host_client.get(_url(name, tournament, pk=foreign.pk)).status_code == 404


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


def _sport_url(sport, tournament):
    return reverse(f"{sport}:volunteers", kwargs={"slug": tournament.slug})


def _committee_client(client, tournament, sport):
    user = UserFactory()
    StaffGrantFactory(tournament=tournament, user=user, role=f"{sport}.committee")
    client.force_login(user)
    return client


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


@pytest.mark.parametrize("sport", ["rescue", "soccer"])
def test_sport_pages_are_for_hosts_and_that_sports_committee(client_for, client, tournament, sport):
    assert_access(
        client_for, _sport_url(sport, tournament), anon="login", viewer=403, scorer=403, host=200
    )
    other = "soccer" if sport == "rescue" else "rescue"
    _committee_client(client, tournament, sport)
    assert client.get(_sport_url(sport, tournament)).status_code == 200
    assert client.get(_sport_url(other, tournament)).status_code == 403
    assert client.get(_url("volunteer_list", tournament)).status_code == 403


def test_a_committee_save_keeps_the_other_sports_roles(client, tournament, vocabulary):
    volunteer = VolunteerFactory(
        tournament=tournament, league_type="rescue", staff_roles=["soccer.scorekeeper"]
    )
    VolunteerAssignmentFactory(volunteer=volunteer, role=vocabulary["timekeeper"])
    _committee_client(client, tournament, "rescue").post(
        f"{_url('volunteer_inline_assign', tournament)}?sport=rescue",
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


def test_a_committee_cannot_save_another_sports_volunteer(client, tournament):
    volunteer = VolunteerFactory(tournament=tournament, league_type="soccer")
    response = _committee_client(client, tournament, "rescue").post(
        f"{_url('volunteer_inline_assign', tournament)}?sport=rescue",
        {"row": [volunteer.pk], f"row_type_{volunteer.pk}": "rescue"},
    )
    assert response.status_code == 302
    volunteer.refresh_from_db()
    assert volunteer.league_type == "soccer"


def test_a_committee_sees_names_but_no_host_only_links(client, tournament):
    volunteer = VolunteerFactory(tournament=tournament, league_type="rescue", last_name="Lovelace")
    response = _committee_client(client, tournament, "rescue").get(_sport_url("rescue", tournament))
    html = response.content.decode()
    assert "Lovelace" in html
    assert _url("volunteer_detail", tournament, pk=volunteer.pk) not in html
    assert _url("volunteer_create", tournament) not in html


def test_a_save_from_a_sports_page_returns_to_it(host_client, tournament):
    volunteer = VolunteerFactory(tournament=tournament, league_type="rescue")
    response = host_client.post(
        f"{_url('volunteer_inline_assign', tournament)}?sport=rescue",
        {"row": [volunteer.pk], f"row_type_{volunteer.pk}": "rescue", "query": "q=ada"},
    )
    assert response["Location"] == f"{_sport_url('rescue', tournament)}?q=ada"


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


def test_the_inline_save_writes_only_the_posted_rows_with_their_roles_as_posted(
    host_client, tournament, vocabulary
):
    desk = VolunteerRoleFactory(tournament=tournament, league=None, name="Desk")
    timekeeper = vocabulary["timekeeper"]
    changed = VolunteerFactory(tournament=tournament)
    cleared = VolunteerFactory(tournament=tournament, league_type="soccer")
    untouched = VolunteerFactory(tournament=tournament, league_type="soccer")
    for volunteer in (changed, cleared, untouched):
        VolunteerAssignmentFactory(volunteer=volunteer, role=timekeeper)

    host_client.post(
        _url("volunteer_inline_assign", tournament),
        {
            "row": [changed.pk, cleared.pk],
            f"row_type_{changed.pk}": "rescue",
            f"row_roles_{changed.pk}": [vocabulary["maze"].pk, desk.pk],
            # Back to "not set", and no role ticked: both really clear.
            f"row_type_{cleared.pk}": "",
        },
    )

    for volunteer in (changed, cleared, untouched):
        volunteer.refresh_from_db()
    assert changed.league_type == "rescue"
    assert {a.role for a in changed.assignments.all()} == {vocabulary["maze"], desk}
    assert cleared.league_type == ""
    assert cleared.assignments.count() == 0
    assert untouched.league_type == "soccer"
    assert untouched.assignments.count() == 1


@pytest.mark.parametrize("bad", ["league type", "row"])
def test_autosave_refuses_a_row_it_cannot_save(host_client, tournament, bad):
    volunteer = VolunteerFactory(tournament=tournament, league_type="soccer")
    posted = (
        {"row": [volunteer.pk], f"row_type_{volunteer.pk}": "curling"}
        if bad == "league type"
        else {"row": ["999999"]}
    )

    response = host_client.post(
        _url("volunteer_inline_assign", tournament), posted, headers={"x-requested-with": "fetch"}
    )

    assert response.status_code == 400
    assert response.json()["ok"] is False
    volunteer.refresh_from_db()
    assert volunteer.league_type == "soccer"


def test_inline_save_ignores_foreign_rows_and_roles(host_client, tournament, vocabulary):
    foreign = VolunteerFactory()
    foreign_role = VolunteerRoleFactory()
    volunteer = VolunteerFactory(tournament=tournament)

    host_client.post(
        _url("volunteer_inline_assign", tournament),
        {
            "row": [volunteer.pk, foreign.pk],
            f"row_roles_{volunteer.pk}": [foreign_role.pk],
            f"row_roles_{foreign.pk}": [vocabulary["maze"].pk],
        },
    )
    assert volunteer.assignments.count() == 0
    assert foreign.assignments.count() == 0


def test_the_list_posts_back_the_staff_roles_each_row_shows(host_client, tournament):
    judge = VolunteerFactory(tournament=tournament, staff_roles=["rescue.judge"])

    for params in ({}, {"view": "grid"}):
        body = host_client.get(_url("volunteer_list", tournament), params).content.decode()
        assert f'name="shown_{judge.pk}" value="rescue.judge"' in body


def test_the_create_form_suggests_the_next_free_id_but_the_edit_form_keeps_the_stored_one(
    host_client, tournament
):
    VolunteerFactory(tournament=tournament, external_id="7")
    VolunteerFactory(tournament=tournament, external_id="not-a-number")
    stored = VolunteerFactory(tournament=tournament, external_id="3")

    create = host_client.get(_url("volunteer_create", tournament)).context["form"]
    assert create.fields["external_id"].initial == "8"

    edit = host_client.get(_url("volunteer_edit", tournament, pk=stored.pk)).context["form"]
    assert not edit.fields["external_id"].initial, "no suggestion overrides a stored id"
    assert edit.initial["external_id"] == "3"


def test_saving_an_edit_returns_to_the_page_that_linked_it(host_client, tournament):
    volunteer = VolunteerFactory(tournament=tournament, email="ada@example.org")
    back = f"{_url('volunteer_list', tournament)}?league_type=rescue"
    response = host_client.post(
        f"{_url('volunteer_edit', tournament, pk=volunteer.pk)}?next={quote(back)}",
        {"first_name": "Ada", "last_name": "Lovelace", "email": "ada@example.org", "notes": ""},
    )
    assert response.status_code == 302
    assert response["Location"] == back


def test_create_writes_profile_preferences_and_assignments(host_client, tournament, vocabulary):
    response = host_client.post(
        _url("volunteer_create", tournament),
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
    assert (volunteer.gender, volunteer.age, volunteer.league_type) == ("female", 31, "rescue")
    assert volunteer.preferences == "Maze judge, else referee"
    assert [a.role for a in volunteer.assignments.all()] == [vocabulary["maze"]]
    assert list(volunteer.experience.all()) == [vocabulary["event"]]


def test_deleting_a_custom_role_drops_its_assignments(host_client, tournament, vocabulary):
    volunteer = VolunteerFactory(tournament=tournament)
    VolunteerAssignmentFactory(volunteer=volunteer, role=vocabulary["maze"])

    response = host_client.post(_url("volunteer_role_delete", tournament, pk=vocabulary["maze"].pk))

    assert response.status_code == 302
    assert not VolunteerRole.objects.filter(pk=vocabulary["maze"].pk).exists()
    assert volunteer.assignments.count() == 0


@pytest.mark.parametrize(
    ("rows", "header"),
    [
        pytest.param(
            [{"first_name": "Bad", "last_name": "Row", "gender": "alien"}], None, id="row errors"
        ),
        pytest.param([], "nonsense", id="whole-file errors"),
    ],
)
def test_a_failing_upload_discards_the_stash_of_the_earlier_clean_one(
    host_client, tournament, rows, header
):
    _upload(host_client, tournament, {"first_name": "Ada", "last_name": "Lovelace"})
    host_client.post(
        _url("volunteer_import", tournament), {"csv_file": volunteer_csv(*rows, header=header)}
    )

    _confirm(host_client, tournament)

    assert Volunteer.objects.count() == 0


def test_import_creates_and_updates_in_one_pass(host_client, tournament, vocabulary):
    existing = VolunteerFactory(
        tournament=tournament,
        first_name="Ada",
        last_name="Lovelace",
        email="ada@example.org",
        age=31,
        country="GB",
        preferences="Keep me",
    )

    preview = _upload(
        host_client,
        tournament,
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
    assert preview.context["summary"] == {"create": 1, "update": 1, "error": 0, "new_roles": 0}
    _confirm(host_client, tournament)

    grace = Volunteer.objects.get(email="grace@example.org")
    assert grace.preferences == "Anything outdoors"
    assert [a.role for a in grace.assignments.all()] == [vocabulary["maze"]]
    assert list(grace.experience.all()) == [vocabulary["event"]]

    existing.refresh_from_db()
    assert existing.age == 32, "a filled cell updates"
    assert existing.last_name == "L"
    assert existing.country.code == "GB", "a blank cell leaves the stored value alone"
    assert existing.preferences == "Keep me", "a blank preferences cell leaves it alone"


def test_a_re_import_never_touches_the_assignments_made_here(host_client, tournament, vocabulary):
    """Who works where is decided in the scoreboard; the registration export must not undo it."""
    existing = VolunteerFactory(
        tournament=tournament, external_id="42", email="ada@example.org", league_type="soccer"
    )
    VolunteerAssignmentFactory(volunteer=existing, role=vocabulary["timekeeper"])

    _upload(
        host_client,
        tournament,
        {
            "id": "42",
            "first_name": "Ada",
            "last_name": "Lovelace",
            "email": "ada@example.org",
            "assigned_roles": "Rescue · Maze Judge",
        },
    )
    _confirm(host_client, tournament)

    existing.refresh_from_db()
    assert existing.last_name == "Lovelace", "profile cells still update"
    assert existing.league_type == "soccer"
    assert [a.role for a in existing.assignments.all()] == [vocabulary["timekeeper"]]


def test_import_creates_the_roles_the_file_names_once(host_client, tournament, vocabulary):
    preview = _upload(
        host_client,
        tournament,
        {
            "first_name": "Grace",
            "last_name": "Hopper",
            "email": "grace@example.org",
            "assigned_roles": "Rescue · Ramp Judge;Runner",
        },
    )
    assert preview.context["summary"]["new_roles"] == 2
    _confirm(host_client, tournament)

    ramp = VolunteerRole.objects.get(tournament=tournament, name="Ramp Judge")
    runner = VolunteerRole.objects.get(tournament=tournament, name="Runner")
    assert ramp.league == vocabulary["rescue"]
    assert runner.league is None, "an unqualified role becomes a general role"
    grace = Volunteer.objects.get(email="grace@example.org")
    assert {a.role for a in grace.assignments.all()} == {ramp, runner}

    # The role exists by now: the next file uses it instead of creating another.
    _upload(
        host_client,
        tournament,
        {
            "first_name": "Alan",
            "last_name": "Turing",
            "email": "alan@example.org",
            "assigned_roles": "Runner",
        },
    )
    _confirm(host_client, tournament)
    assert VolunteerRole.objects.filter(tournament=tournament, name="Runner").count() == 1


def test_confirming_twice_imports_once(host_client, tournament):
    _upload(
        host_client,
        tournament,
        {"first_name": "Grace", "last_name": "Hopper", "email": "grace@example.org"},
    )
    _confirm(host_client, tournament)
    _confirm(host_client, tournament)
    assert Volunteer.objects.count() == 1


def test_import_rolls_back_everything_when_a_row_dies(host_client, tournament, monkeypatch):
    """A row that fails at write time must not leave half an import behind."""
    _upload(
        host_client,
        tournament,
        {"first_name": "Grace", "last_name": "Hopper", "email": "grace@example.org"},
        {"first_name": "Alan", "last_name": "Turing", "email": "alan@example.org"},
    )

    from core.views import volunteer as volunteer_views

    original = volunteer_views.VolunteerImportConfirmView.apply_row

    def explode(self, row):
        if row["data"]["email"] == "alan@example.org":
            raise Volunteer.DoesNotExist
        return original(self, row)

    monkeypatch.setattr(volunteer_views.VolunteerImportConfirmView, "apply_row", explode)
    _confirm(host_client, tournament)

    assert Volunteer.objects.count() == 0


def test_sidebar_shows_volunteers_only_to_managers(client_for, tournament):
    host_page = client_for("host").get(_url("dashboard", tournament))
    assert b"Volunteers" in host_page.content
    scorer_page = client_for("scorer").get(_url("dashboard", tournament))
    assert b"Volunteers" not in scorer_page.content
