"""Volunteer edits: the inline role save, the volunteer form and roles."""

from urllib.parse import quote

import pytest
from django.db import IntegrityError

from core.models import StaffGrant, Volunteer, VolunteerRole
from core.tests.factories import (
    UserFactory,
    VolunteerAssignmentFactory,
    VolunteerFactory,
    VolunteerRoleFactory,
)
from core.tests.volunteer_views_helpers import _committee_client, _sport_url, _url
from core.tests.volunteer_views_helpers import _public_tournament as _public_tournament
from core.tests.volunteer_views_helpers import tour as tour
from core.tests.volunteer_views_helpers import vocabulary as vocabulary

pytestmark = pytest.mark.django_db


def test_a_foreign_volunteer_pk_is_not_found(host_client, tournament):
    foreign = VolunteerFactory()
    for name in ("volunteer_edit", "volunteer_delete"):
        assert host_client.get(_url(name, tournament, pk=foreign.pk)).status_code == 404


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


def test_a_save_from_a_sports_page_returns_to_it(host_client, tournament):
    volunteer = VolunteerFactory(tournament=tournament, league_type="rescue")
    response = host_client.post(
        f"{_url('volunteer_inline_assign', tournament)}?sport=rescue",
        {"row": [volunteer.pk], f"row_type_{volunteer.pk}": "rescue", "query": "q=ada"},
    )
    assert response["Location"] == f"{_sport_url('rescue', tournament)}?q=ada"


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
