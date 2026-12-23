"""The people import (``/people/import/``): the preview, what a confirmed file creates and updates,
and what a failing or repeated upload leaves behind."""

import pytest

from core.models import Person, Role
from core.people.csv_import import COLUMN_ORDER
from core.people.service import permission_role
from core.tests.facet_runner import run_facets
from core.tests.factories import PersonFactory, RoleAssignmentFactory, volunteer_csv
from core.tests.people_views_helpers import _url
from core.tests.people_views_helpers import tour as tour
from core.tests.people_views_helpers import vocabulary as vocabulary
from core.tests.volunteer_import_helpers import post_confirm

pytestmark = pytest.mark.django_db

HEADER = ",".join(COLUMN_ORDER)


@pytest.fixture(autouse=True)
def _public_tournament(public_tournament):
    """Public on purpose: volunteer data must stay host-only even then."""


def facet_the_import_never_creates_a_role_named_like_a_built_in(tournament, vocabulary):
    """A built-in renamed after the preview: the stashed custom role is refused, not made, in a
    league or not."""
    from django.core.exceptions import ValidationError

    from core.views.people import PeopleImportConfirmView

    keeper = permission_role(tournament, "soccer.inspector")
    keeper.name = "Score desk"
    keeper.save(update_fields=["name"])
    view = PeopleImportConfirmView()
    view.kwargs = {"slug": tournament.slug}
    for league_pk in (None, vocabulary["soccer"].pk):
        spec = {"pk": None, "builtin": "", "league_pk": league_pk, "name": "score DESK"}
        with pytest.raises(ValidationError, match="built-in role"):
            view.ensure_roles([{"data": {"assigned_role_specs": [spec]}}])
    assert not Role.objects.filter(tournament=tournament, name__iexact="score desk", permission="")


def facet_a_failing_upload_discards_the_stash_of_the_earlier_clean_one(host_client, tournament):
    for rows, header in (
        ([{"first_name": "Bad", "last_name": "Row", "country": "XX"}], None),  # row errors
        ([], "nonsense"),  # whole-file errors
    ):
        _upload(host_client, tournament, {"first_name": "Ada", "last_name": "Lovelace"})
        host_client.post(
            _url("people_import", tournament), {"csv_file": volunteer_csv(*rows, header=header)}
        )

        _confirm(host_client, tournament)

        assert Person.objects.count() == 0, header


def facet_import_creates_and_updates_in_one_pass(host_client, tournament, vocabulary):
    existing = PersonFactory(
        tournament=tournament,
        first_name="Ada",
        last_name="Lovelace",
        email="ada@example.org",
        english_proficiency="fluent",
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
            "country": "US",
            "english_proficiency": "native",
            "experience": "RoboCup Bordeaux (2023)",
            "preferences": "Anything outdoors",
            "assigned_roles": "Rescue · Maze Judge",
        },
        {
            "first_name": "Ada",
            "last_name": "L",
            "email": "ada@example.org",
            "english_proficiency": "basic",
        },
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

    grace = Person.objects.get(email="grace@example.org")
    assert grace.preferences == "Anything outdoors"
    assert [a.role for a in grace.assignments.all()] == [vocabulary["maze"]]
    assert list(grace.experience.all()) == [vocabulary["event"]]

    existing.refresh_from_db()
    assert existing.english_proficiency == "basic", "a filled cell updates"
    assert existing.last_name == "L"
    assert existing.country.code == "GB", "a blank cell leaves the stored value alone"
    assert existing.preferences == "Keep me", "a blank preferences cell leaves it alone"


def facet_a_re_import_never_touches_the_assignments_made_here(host_client, tournament, vocabulary):
    """Who works where is decided in the scoreboard; the registration export must not undo it."""
    existing = PersonFactory(
        tournament=tournament, external_id="42", email="ada@example.org", league_type="soccer"
    )
    RoleAssignmentFactory(person=existing, role=vocabulary["timekeeper"])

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


def facet_import_creates_the_roles_the_file_names_once(host_client, tournament, vocabulary):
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
    assert b"will be created" in preview.content
    _confirm(host_client, tournament)

    ramp = Role.objects.get(tournament=tournament, name="Ramp Judge")
    runner = Role.objects.get(tournament=tournament, name="Runner")
    assert ramp.league == vocabulary["rescue"]
    assert runner.league is None, "an unqualified role becomes a general role"
    grace = Person.objects.get(email="grace@example.org")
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
    assert Role.objects.filter(tournament=tournament, name="Runner").count() == 1


def facet_confirming_twice_imports_once(host_client, tournament):
    _upload(
        host_client,
        tournament,
        {"first_name": "Grace", "last_name": "Hopper", "email": "grace@example.org"},
    )
    _confirm(host_client, tournament)
    _confirm(host_client, tournament)
    assert Person.objects.count() == 1


def facet_import_rolls_back_everything_when_a_row_dies(host_client, tournament, monkeypatch):
    """A row that fails at write time must not leave half an import behind."""
    _upload(
        host_client,
        tournament,
        {"first_name": "Grace", "last_name": "Hopper", "email": "grace@example.org"},
        {"first_name": "Alan", "last_name": "Turing", "email": "alan@example.org"},
    )

    from core.views import people as people_views

    original = people_views.PeopleImportConfirmView.apply_row

    def explode(self, row):
        if row["data"]["email"] == "alan@example.org":
            raise Person.DoesNotExist
        return original(self, row)

    with monkeypatch.context() as patch:
        patch.setattr(people_views.PeopleImportConfirmView, "apply_row", explode)
        _confirm(host_client, tournament)

    assert Person.objects.count() == 0


def facet_the_csv_template_downloads_as_a_file(host_client, tour, vocabulary):
    response = host_client.get(_url("people_import_template", tour))
    assert response.status_code == 200
    assert response["Content-Type"] == "text/csv"
    assert "volunteers-template.csv" in response["Content-Disposition"]
    body = response.content.decode("utf-8")
    assert body.splitlines()[0] == HEADER
    assert "Rescue" in body, "the example row uses this tournament's own leagues"


def facet_preview_confirm_names_the_volunteers_it_overwrites(host_client, tournament, vocabulary):
    PersonFactory(
        tournament=tournament,
        first_name="Ada",
        last_name="Lovelace",
        email="ada@example.org",
        age=31,
        english_proficiency="fluent",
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
            "country": "US",
            "english_proficiency": "native",
        },
    )
    html = preview.content.decode()
    assert "<strong>Replaces:</strong>" in html
    assert "1 existing volunteer: Ada Lovelace (" in html
    assert "English fluent to native" in html
    assert "age 31 to 32" in html
    assert "assigned roles are left as they are; 1 new volunteer added" in html


def _upload(host_client, tournament, *rows):
    """Preview a file; the response carries the preview's context."""
    return host_client.post(_url("people_import", tournament), {"csv_file": volunteer_csv(*rows)})


def _confirm(host_client, tournament):
    return post_confirm(host_client, tournament, {"confirm_staff": "on"}, follow=True)


def test_the_people_import_previews_creates_updates_and_rolls_back(
    host_client, tournament, vocabulary, monkeypatch, client, host, tour
):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_the_import_never_creates_a_role_named_like_a_built_in,
        facet_a_failing_upload_discards_the_stash_of_the_earlier_clean_one,
        facet_import_creates_and_updates_in_one_pass,
        facet_a_re_import_never_touches_the_assignments_made_here,
        facet_import_creates_the_roles_the_file_names_once,
        facet_confirming_twice_imports_once,
        facet_import_rolls_back_everything_when_a_row_dies,
        facet_the_csv_template_downloads_as_a_file,
        facet_preview_confirm_names_the_volunteers_it_overwrites,
    )
