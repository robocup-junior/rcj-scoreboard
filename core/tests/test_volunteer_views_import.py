"""Volunteer CSV import: preview, confirm, new roles and the template."""

import io

import pytest

from core.models import Volunteer, VolunteerRole
from core.tests.factories import VolunteerAssignmentFactory, VolunteerFactory, volunteer_csv
from core.tests.volunteer_import_helpers import post_confirm
from core.tests.volunteer_views_helpers import _public_tournament as _public_tournament
from core.tests.volunteer_views_helpers import _url
from core.tests.volunteer_views_helpers import tour as tour
from core.tests.volunteer_views_helpers import vocabulary as vocabulary
from core.volunteers.csv_import import COLUMN_ORDER

pytestmark = pytest.mark.django_db


def _upload(host_client, tournament, *rows):
    """Preview a file; the response carries the preview's context."""
    return host_client.post(
        _url("volunteer_import", tournament), {"csv_file": volunteer_csv(*rows)}
    )


def _confirm(host_client, tournament):
    return post_confirm(host_client, tournament, {"confirm_staff": "on"}, follow=True)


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


HEADER = ",".join(COLUMN_ORDER)


def _csv_upload(*rows: dict):
    columns = HEADER.split(",")
    lines = [HEADER]
    for row in rows:
        lines.append(",".join(f'"{row.get(column, "")}"' for column in columns))
    upload = io.BytesIO(("\n".join(lines) + "\n").encode("utf-8"))
    upload.name = "volunteers.csv"
    return upload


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
