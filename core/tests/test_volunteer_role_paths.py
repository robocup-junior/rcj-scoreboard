"""The volunteer pages give and take roles through ``core.people.service.assign_roles``: replacing a
custom role by a built-in one, the refusal for roles the caller may not give, the ``shown``
rule, and the CSV import's checks. Callers are real users (hosts, sport committees)."""

import io

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse

from core.forms.volunteer import VolunteerForm
from core.models import League, Person, Role, RoleAssignment, TournamentMembership
from core.people.csv_import import COLUMN_ORDER, parse_volunteers_csv
from core.people.service import assign_roles, grantable_keys
from core.tests.facet_runner import run_facets
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleAssignmentFactory,
    RoleFactory,
    UserFactory,
)
from core.tests.volunteer_import_helpers import post_confirm
from core.views.people import _session_key_for
from tests.helpers import give_permission, held_keys, permission_assignments

pytestmark = pytest.mark.django_db

JUDGE = "rescue.judge"
SCOREKEEPER = "soccer.inspector"
FETCH = {"HTTP_X_REQUESTED_WITH": "fetch"}
REFUSED_JUDGE = "You cannot give or take away Rescue judge"


@pytest.fixture(autouse=True)
def no_default_roles(tournament):
    """These tests count the staff grants a file asks for; a default role (#413) would add
    its own to every new volunteer with an email."""
    tournament.default_roles.clear()


@pytest.fixture
def soccer_chair(tournament):
    user = UserFactory()
    give_permission(user, tournament, "soccer.committee")
    return user


def _url(name, tour, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tour.slug, **kwargs})


def _assign(client, tournament, volunteer, *tokens, shown=None, sport=""):
    """Post one row as a freshly loaded page would: ``shown`` defaults to the staff roles held."""
    if shown is None:
        shown = held_keys(tournament, Person.objects.get(pk=volunteer.pk).user)
    url = _url("people_inline_assign", tournament) + (f"?sport={sport}" if sport else "")
    return client.post(
        url,
        {
            "row": [volunteer.pk],
            f"row_type_{volunteer.pk}": volunteer.league_type,
            f"row_roles_{volunteer.pk}": [str(t) for t in tokens],
            f"shown_{volunteer.pk}": list(shown),
        },
        **FETCH,
    )


def _held(tournament, email):
    return set(
        permission_assignments(tournament)
        .filter(person__user__email=email)
        .values_list("role__permission", flat=True)
    )


def _listed_tokens(client, tournament, volunteer):
    response = client.get(_url("people", tournament))
    return next(v for v in response.context["people"] if v.pk == volunteer.pk).assigned_tokens


def _upload(*rows: dict):
    lines = [",".join(COLUMN_ORDER)]
    for row in rows:
        lines.append(",".join(f'"{row.get(column, "")}"' for column in COLUMN_ORDER))
    upload = io.BytesIO(("\n".join(lines) + "\n").encode("utf-8"))
    upload.name = "volunteers.csv"
    return upload


# -- replacing a custom role by a built-in one ----------------------------------------


def _merge(client, tournament, role, key, confirmed=True):
    data = {"league": role.league_id or "", "name": role.name, "position": 0, "merge_into": key}
    if confirmed:
        data["confirm_replace"] = "1"
    return client.post(_url("role_edit", tournament, pk=role.pk), data, follow=True)


def facet_replacing_a_role_first_says_what_is_replaced_and_changes_nothing(host_client, tournament):
    custom = RoleFactory(tournament=tournament, league=None, name="Judges")
    RoleAssignmentFactory(
        person=PersonFactory(
            tournament=tournament, first_name="Jo", last_name="Holder", email="jo@example.test"
        ),
        role=custom,
    )

    response = _merge(host_client, tournament, custom, JUDGE, confirmed=False)

    html = response.content.decode()
    assert response.status_code == 200
    assert "<strong>Replaces:</strong>" in html
    assert "held by 1 volunteer (Jo Holder)" in html
    assert "the built-in role" in html and 'name="confirm_replace"' in html
    assert Role.objects.filter(pk=custom.pk).exists()
    assert not permission_assignments(tournament, key=JUDGE).exists()


def facet_a_custom_role_is_replaced_by_the_built_in_role_for_its_holders(host_client, tournament):
    league = LeagueFactory(tournament=tournament)
    custom = RoleFactory(tournament=tournament, league=league, name="Judge")
    holder = PersonFactory(tournament=tournament, email="merged@example.test")
    RoleAssignmentFactory(person=holder, role=custom)
    bystander = PersonFactory(tournament=tournament)

    response = _merge(host_client, tournament, custom, JUDGE)

    assert response.redirect_chain[-1][0] == _url("roles", tournament)
    assert not Role.objects.filter(pk=custom.pk).exists()
    assert not RoleAssignment.objects.filter(person=holder, role__permission="").exists()
    assert _held(tournament, "merged@example.test") == {JUDGE}
    assert JUDGE in _listed_tokens(host_client, tournament, holder)
    assert JUDGE not in _listed_tokens(host_client, tournament, bystander)
    assert any("merged@example.test" in message.to for message in mail.outbox)


def facet_replacing_a_role_points_the_wishes_naming_it_at_the_built_in_role(
    host_client, tournament
):
    custom = RoleFactory(tournament=tournament, league=None, sport="rescue", name="Line judge")
    applicant = PersonFactory(
        tournament=tournament,
        status=Person.Status.APPLIED,
        preferred_roles=[{"rank": 1, "role_name": "Line judge", "league": None}],
    )

    _merge(host_client, tournament, custom, JUDGE)

    applicant = Person.objects.get(pk=applicant.pk)
    judge = Role.objects.get(tournament=tournament, permission=JUDGE)
    assert applicant.preferred_roles == [{"rank": 1, "role_name": judge.name, "league": None}]
    assert applicant.wished_sports() == {"rescue"}


def facet_replacing_a_role_whose_holder_has_no_email_changes_nothing(host_client, tournament):
    custom = RoleFactory(tournament=tournament, league=None, name="Judges")
    RoleAssignmentFactory(person=PersonFactory(tournament=tournament, email=""), role=custom)

    response = _merge(host_client, tournament, custom, JUDGE)

    assert response.status_code == 400
    assert Role.objects.filter(pk=custom.pk).exists()
    assert RoleAssignment.objects.filter(role=custom).count() == 1
    assert not permission_assignments(tournament, key=JUDGE).exists()


# -- the shown rule -------------------------------------------------------------------


def facet_a_stale_page_does_not_take_back_a_role_given_after_it_rendered(host_client, tournament):
    volunteer = PersonFactory(tournament=tournament)
    _assign(host_client, tournament, volunteer, JUDGE)  # another tab gives the judge role

    # This tab rendered before that: it showed no permission role, and the host only ticked a
    # custom one.
    custom = RoleFactory(tournament=tournament, name="Desk")
    assert _assign(host_client, tournament, volunteer, custom.pk, shown=[]).status_code == 200

    assert _held(tournament, volunteer.email) == {JUDGE}
    assert RoleAssignment.objects.filter(person=volunteer, role=custom).exists()


def facet_a_page_that_showed_the_role_takes_it_back(host_client, tournament):
    volunteer = PersonFactory(tournament=tournament)
    _assign(host_client, tournament, volunteer, JUDGE)

    assert _assign(host_client, tournament, volunteer).status_code == 200

    assert _held(tournament, volunteer.email) == set()


# -- roles the caller may not give ----------------------------------------------------


def facet_assign_roles_refuses_another_sports_permission_role(tournament, soccer_chair):
    volunteer = PersonFactory(tournament=tournament)

    with pytest.raises(ValidationError, match=REFUSED_JUDGE):
        assign_roles(volunteer, [JUDGE, SCOREKEEPER], by=soccer_chair)

    assert not volunteer.assignments.exists()


def facet_assign_roles_refuses_another_sports_role_without_a_permission(tournament, soccer_chair):
    rescue_league = LeagueFactory(tournament=tournament, league_type=League.Type.RESCUE)
    maze = RoleFactory(tournament=tournament, league=rescue_league, name="Maze judge")
    desk = RoleFactory(tournament=tournament, name="Desk")
    volunteer = PersonFactory(tournament=tournament)

    with pytest.raises(ValidationError, match=f"You cannot give or take away {maze.label}"):
        assign_roles(volunteer, [str(maze.pk), str(desk.pk)], by=soccer_chair)
    assert not volunteer.assignments.exists()

    assert assign_roles(volunteer, [str(desk.pk)], by=soccer_chair) == []
    assert RoleAssignment.objects.filter(person=volunteer, role=desk).exists()


def facet_assign_roles_refuses_to_take_back_what_the_caller_may_not_give(
    tournament, host, soccer_chair
):
    volunteer = PersonFactory(tournament=tournament)
    assign_roles(volunteer, [JUDGE], by=host)

    with pytest.raises(ValidationError, match=REFUSED_JUDGE):
        assign_roles(volunteer, [], by=soccer_chair)

    assert _held(tournament, volunteer.email) == {JUDGE}


def facet_a_committee_cannot_give_another_sports_role_on_its_volunteers_page(
    client, tournament, soccer_chair
):
    rescue_league = LeagueFactory(tournament=tournament, league_type=League.Type.RESCUE)
    maze = RoleFactory(tournament=tournament, league=rescue_league, name="Maze judge")
    soccer_league = LeagueFactory(tournament=tournament, league_type=League.Type.SOCCER)
    field = RoleFactory(tournament=tournament, league=soccer_league, name="Field crew")
    volunteer = PersonFactory(tournament=tournament, league_type="soccer")
    client.force_login(soccer_chair)

    _assign(client, tournament, volunteer, maze.pk, "soccer.committee", JUDGE, sport="soccer")
    assert not volunteer.assignments.exists()

    response = _assign(client, tournament, volunteer, field.pk, sport="soccer")
    assert response.status_code == 200
    assert list(volunteer.assignments.values_list("role", flat=True)) == [field.pk]


def facet_the_form_offers_no_role_the_caller_may_not_give_and_the_service_refuses_it(
    tournament, soccer_chair
):
    volunteer = PersonFactory(tournament=tournament, email="judy@example.test")
    data = {
        "first_name": volunteer.first_name,
        "last_name": volunteer.last_name,
        "email": volunteer.email,
        "gender": "female",
        "age": "27",
        "country": "SK",
        "english_proficiency": "fluent",
        "link_account": "on",
        "assigned_roles": [JUDGE],
    }
    form = VolunteerForm(data, instance=volunteer, tournament=tournament, actor=soccer_chair)
    assert not form.is_valid()  # the Decide picker offers a Soccer committee no Rescue role
    assert "is not one of the available choices" in str(form.errors["assigned_roles"])

    with pytest.raises(ValidationError, match=REFUSED_JUDGE), transaction.atomic():
        assign_roles(volunteer, [JUDGE], by=soccer_chair)

    assert not permission_assignments(tournament, key=JUDGE).exists()


# -- the CSV import -------------------------------------------------------------------


def facet_import_preview_flags_a_role_the_caller_may_not_give(tournament, soccer_chair):
    upload = _upload(
        {
            "first_name": "J",
            "last_name": "J",
            "email": "j@example.test",
            "assigned_roles": "Rescue judge",
        },
        {
            "first_name": "S",
            "last_name": "S",
            "email": "s@example.test",
            "assigned_roles": "Robot inspector",
        },
    )

    parsed = parse_volunteers_csv(
        upload, tournament, grantable=grantable_keys(soccer_chair, tournament)
    )

    judge_row, keeper_row = parsed.rows
    assert judge_row.action == "error"
    assert REFUSED_JUDGE in judge_row.errors["assigned_roles"]
    assert keeper_row.action == "create"


def facet_import_confirm_rechecks_the_caller(host_client, tournament, host):
    row = {
        "first_name": "J",
        "last_name": "J",
        "email": "j@example.test",
        "assigned_roles": "Rescue judge",
    }
    host_client.post(_url("people_import", tournament), {"csv_file": _upload(row)})
    # Between preview and confirm the host became a soccer committee member instead.
    TournamentMembership.objects.filter(user=host, tournament=tournament).delete()
    give_permission(host, tournament, "soccer.committee")

    response = post_confirm(host_client, tournament, {"confirm_staff": "on"})

    assert response.status_code == 403
    assert not Person.objects.filter(tournament=tournament, email="j@example.test").exists()
    assert not permission_assignments(tournament, key=JUDGE).exists()


def facet_confirm_from_an_older_preview_tab_imports_nothing_and_shows_the_newest_preview(
    host_client, tournament
):
    old = {"first_name": "Old", "last_name": "Tab", "email": "old@example.test"}
    new = {
        "first_name": "New",
        "last_name": "Tab",
        "email": "new@example.test",
        "assigned_roles": "Rescue judge",
    }
    url = _url("people_import", tournament)
    host_client.post(url, {"csv_file": _upload(old)})
    old_id = host_client.session[_session_key_for(tournament)]["preview_id"]
    preview = host_client.post(url, {"csv_file": _upload(new)})
    new_id = host_client.session[_session_key_for(tournament)]["preview_id"]
    assert old_id != new_id
    assert f'name="preview_id" value="{new_id}"' in preview.content.decode()
    mail.outbox.clear()

    stale = host_client.post(
        _url("people_import_confirm", tournament),
        {"preview_id": old_id, "confirm_staff": "on"},
    )

    assert stale.status_code == 400
    body = stale.content.decode()
    assert "out of date" in body
    assert "new@example.test" in body
    assert f'name="preview_id" value="{new_id}"' in body
    assert not (
        Person.objects.filter(tournament=tournament)
        .exclude(assignments__role__permission="soccer.committee")
        .exists()
    )
    assert not get_user_model().objects.filter(email="new@example.test").exists()
    assert mail.outbox == []

    # The newest preview still confirms.
    post_confirm(host_client, tournament, {"confirm_staff": "on"})
    assert _held(tournament, "new@example.test") == {JUDGE}
    assert not Person.objects.filter(email="old@example.test").exists()


def facet_confirm_without_a_preview_id_is_refused(host_client, tournament):
    row = {"first_name": "A", "last_name": "B", "email": "a@example.test"}
    host_client.post(_url("people_import", tournament), {"csv_file": _upload(row)})
    refused = host_client.post(_url("people_import_confirm", tournament))
    assert refused.status_code == 400
    assert not (
        Person.objects.filter(tournament=tournament)
        .exclude(assignments__role__permission="soccer.committee")
        .exists()
    )


def test_the_volunteer_pages_give_and_take_roles_through_the_service(
    host_client, tournament, soccer_chair, host, client
):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_replacing_a_role_first_says_what_is_replaced_and_changes_nothing,
        facet_a_custom_role_is_replaced_by_the_built_in_role_for_its_holders,
        facet_replacing_a_role_points_the_wishes_naming_it_at_the_built_in_role,
        facet_replacing_a_role_whose_holder_has_no_email_changes_nothing,
        facet_a_stale_page_does_not_take_back_a_role_given_after_it_rendered,
        facet_a_page_that_showed_the_role_takes_it_back,
        facet_assign_roles_refuses_another_sports_permission_role,
        facet_assign_roles_refuses_another_sports_role_without_a_permission,
        facet_assign_roles_refuses_to_take_back_what_the_caller_may_not_give,
        facet_a_committee_cannot_give_another_sports_role_on_its_volunteers_page,
        facet_the_form_offers_no_role_the_caller_may_not_give_and_the_service_refuses_it,
        facet_import_preview_flags_a_role_the_caller_may_not_give,
        facet_import_confirm_rechecks_the_caller,
        facet_confirm_from_an_older_preview_tab_imports_nothing_and_shows_the_newest_preview,
        facet_confirm_without_a_preview_id_is_refused,
    )
