import io
from urllib.parse import quote

import pytest
from django.db import IntegrityError
from django.test import Client
from django.urls import reverse

from core.models import StaffGrant, Volunteer, VolunteerRole
from core.roles import ROLES
from core.tests.factories import (
    LeagueFactory,
    StaffGrantFactory,
    UserFactory,
    VolunteerAssignmentFactory,
    VolunteerEventFactory,
    VolunteerFactory,
    VolunteerRoleFactory,
    volunteer_csv,
)
from core.tests.volunteer_import_helpers import post_confirm
from core.volunteers.csv_import import COLUMN_ORDER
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
    return post_confirm(host_client, tournament, {"confirm_staff": "on"}, follow=True)


def test_a_foreign_volunteer_pk_is_not_found(host_client, tournament):
    foreign = VolunteerFactory()
    for name in ("volunteer_edit", "volunteer_delete"):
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


def test_a_committee_save_stays_within_its_sport(client, tournament, vocabulary):
    ours = VolunteerFactory(
        tournament=tournament, league_type="rescue", staff_roles=["soccer.scorekeeper"]
    )
    VolunteerAssignmentFactory(volunteer=ours, role=vocabulary["timekeeper"])
    theirs = VolunteerFactory(tournament=tournament, league_type="soccer")
    _committee_client(client, tournament, "rescue").post(
        f"{_url('volunteer_inline_assign', tournament)}?sport=rescue",
        {
            "row": [ours.pk, theirs.pk],
            f"row_type_{ours.pk}": "rescue",
            # A forged committee role and the soccer roles left unticked: neither counts.
            f"row_roles_{ours.pk}": [vocabulary["maze"].pk, "rescue.committee"],
            f"row_type_{theirs.pk}": "rescue",
        },
    )
    assert set(ours.assignments.values_list("role", flat=True)) == {
        vocabulary["maze"].pk,
        vocabulary["timekeeper"].pk,
    }
    roles = set(StaffGrant.objects.filter(user=ours.user).values_list("role", flat=True))
    assert roles == {"soccer.scorekeeper"}
    theirs.refresh_from_db()
    assert theirs.league_type == "soccer", "another sport's volunteer is out of reach"


def test_a_committee_sees_names_but_no_host_only_links(client, tournament):
    volunteer = VolunteerFactory(tournament=tournament, league_type="rescue", last_name="Lovelace")
    response = _committee_client(client, tournament, "rescue").get(_sport_url("rescue", tournament))
    html = response.content.decode()
    assert "Lovelace" in html
    assert _url("volunteer_edit", tournament, pk=volunteer.pk) not in html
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
            "disciplines": ["rescue"],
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
    assert preview.context["summary"] == {
        "create": 1,
        "update": 1,
        "error": 0,
        "new_roles": 0,
        "staff_grants": 0,
        "new_accounts": 0,
        "emails": 0,
    }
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

    from core.views import volunteer_import as volunteer_views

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


HEADER = ",".join(COLUMN_ORDER)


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
    """Public on purpose: volunteer data must stay host-only even then.

    No default roles (#413): these tests are about the file's own roles, and a default
    would add staff grants and the staff confirmation to every import.
    """
    public_tournament.default_roles_excluded = list(ROLES)
    public_tournament.save()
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
    assert (
        response.json()["message"]
        == "Unknown choice of Soccer, Rescue or OnStage for Ada Lovelace."
    )
    volunteer.refresh_from_db()
    assert volunteer.league_type == "soccer"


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


def test_the_list_links_edit_back_to_itself(host_client, tour, vocabulary):
    VolunteerFactory(tournament=tour, league_type="rescue")
    url = f"{_url('volunteer_list', tour)}?league_type=rescue"
    body = host_client.get(url).content.decode()
    assert f"next={quote(url, safe='/')}" in body


def test_garbage_filter_values_do_not_break_the_page(host_client, tour):
    response = host_client.get(_url("volunteer_list", tour), {"role": "abc", "league_type": "?"})
    assert response.status_code == 200
    assert response.context["filters"]["role"] == ""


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


def _bad_header_upload():
    upload = io.BytesIO(b"nonsense\nvalue\n")
    upload.name = "volunteers.csv"
    return upload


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

    response = post_confirm(host_client, tour, follow=True)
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
        post_confirm(host_client, tour)
    assert VolunteerRole.objects.filter(tournament=tour, name="Runner").count() == 1


def test_the_csv_template_downloads_as_a_file(host_client, tour, vocabulary):
    response = host_client.get(_url("volunteer_import_template", tour))
    assert response.status_code == 200
    assert response["Content-Type"] == "text/csv"
    assert "volunteers-template.csv" in response["Content-Disposition"]
    body = response.content.decode("utf-8")
    assert body.splitlines()[0] == HEADER
    assert "Rescue" in body, "the example row uses this tournament's own leagues"


def test_a_committee_cannot_move_its_volunteer_to_another_sport(client, tour, vocabulary):
    volunteer = VolunteerFactory(tournament=tour, league_type="rescue", last_name="Lovelace")
    committee = _committee_client(client, tour, "rescue")
    for target in ("soccer", ""):
        response = committee.post(
            f"{_url('volunteer_inline_assign', tour)}?sport=rescue",
            {"row": [volunteer.pk], f"row_type_{volunteer.pk}": target},
            headers={"x-requested-with": "fetch"},
        )
        assert response.status_code == 400
        assert "Only organizers can move" in response.json()["message"]
        volunteer.refresh_from_db()
        assert volunteer.league_type == "rescue"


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


def test_preview_confirm_names_the_volunteers_it_overwrites(host_client, tournament, vocabulary):
    VolunteerFactory(
        tournament=tournament,
        first_name="Ada",
        last_name="Lovelace",
        email="ada@example.org",
        age=31,
        country="GB",
    )
    preview = _upload(
        host_client,
        tournament,
        {
            "first_name": "Ada",
            "last_name": "Lovelace",
            "email": "ada@example.org",
            "gender": "female",
            "age": "32",
            "country": "GB",
            "english_proficiency": "native",
        },
        {
            "first_name": "Grace",
            "last_name": "Hopper",
            "email": "grace@example.org",
            "gender": "female",
            "age": "45",
            "country": "US",
            "english_proficiency": "native",
        },
    )
    html = preview.content.decode()
    assert "<strong>Replaces:</strong>" in html
    assert "1 existing volunteer: Ada Lovelace (" in html
    assert "age 31 to 32" in html
    assert "assigned roles are left as they are; 1 new volunteer added" in html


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
