"""Built-in volunteer roles: the app's own roles are held, not copied.

A staff role a volunteer holds is a StaffGrant on their login account. The volunteer pages
address it by token (the role's key).
"""

import io

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.urls import reverse

from core.csv_import_volunteer import COLUMN_ORDER
from core.models import StaffGrant, Volunteer, VolunteerAssignment, VolunteerRole
from core.roles import ROLES
from core.tests.factories import LeagueFactory, VolunteerFactory, VolunteerRoleFactory

pytestmark = pytest.mark.django_db

JUDGE = "rescue.judge"
SCOREKEEPER = "soccer.scorekeeper"
FETCH = {"HTTP_X_REQUESTED_WITH": "fetch"}


def _url(name, tour, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tour.slug, **kwargs})


def _assign(host_client, tournament, volunteer, *tokens, shown=None):
    """Post one row as a freshly loaded page would: ``shown`` defaults to the staff roles held."""
    if shown is None:
        user_id = Volunteer.objects.values_list("user_id", flat=True).get(pk=volunteer.pk)
        shown = StaffGrant.objects.filter(tournament=tournament, user_id=user_id).values_list(
            "role", flat=True
        )
    return host_client.post(
        _url("volunteer_inline_assign", tournament),
        {
            "row": [volunteer.pk],
            f"row_roles_{volunteer.pk}": [str(t) for t in tokens],
            f"shown_{volunteer.pk}": list(shown),
        },
        **FETCH,
    )


def _held(tournament, email):
    return set(
        StaffGrant.objects.filter(tournament=tournament, user__email=email).values_list(
            "role", flat=True
        )
    )


def _edit_form(volunteer, **overrides):
    return {
        "first_name": volunteer.first_name,
        "last_name": volunteer.last_name,
        "email": volunteer.email,
        "gender": "female",
        "age": "27",
        "country": "SK",
        "english_proficiency": "fluent",
        "notes": "",
        "preferences": "",
        "league_type": "",
        **overrides,
    }


def _listed_tokens(host_client, tournament, volunteer):
    response = host_client.get(_url("volunteer_list", tournament))
    return next(v for v in response.context["volunteers"] if v.pk == volunteer.pk).assigned_tokens


def test_staff_role_grants_access_to_the_account_with_the_volunteers_email(host_client, tournament):
    volunteer = VolunteerFactory(tournament=tournament, email="Judy@Example.test")

    assert _assign(host_client, tournament, volunteer, JUDGE).status_code == 200

    volunteer.refresh_from_db()
    assert volunteer.user.email == "judy@example.test"
    assert _held(tournament, "judy@example.test") == {JUDGE}
    assert not VolunteerAssignment.objects.filter(volunteer=volunteer).exists(), (
        "built-in roles are held through the grant, not copied into assignments"
    )
    assert JUDGE in _listed_tokens(host_client, tournament, volunteer)
    assert any("judy@example.test" in message.to for message in mail.outbox), (
        "the newly added person is told what they got"
    )


def test_unticking_the_staff_role_revokes_the_grant(host_client, tournament):
    volunteer = VolunteerFactory(tournament=tournament)
    _assign(host_client, tournament, volunteer, JUDGE)

    assert _assign(host_client, tournament, volunteer).status_code == 200

    assert _held(tournament, volunteer.email) == set()
    assert JUDGE not in _listed_tokens(host_client, tournament, volunteer)


def test_a_stale_page_does_not_revoke_a_staff_role_granted_after_it_rendered(
    host_client, tournament
):
    volunteer = VolunteerFactory(tournament=tournament)
    _assign(host_client, tournament, volunteer, JUDGE)  # another tab grants the judge role

    # This tab rendered before that: it showed no staff role, and the host only ticked a
    # custom one.
    custom = VolunteerRoleFactory(tournament=tournament, name="Desk")
    assert _assign(host_client, tournament, volunteer, custom.pk, shown=[]).status_code == 200

    assert _held(tournament, volunteer.email) == {JUDGE}
    assert VolunteerAssignment.objects.filter(volunteer=volunteer, role=custom).exists()


def test_existing_account_is_reused_not_duplicated(host_client, tournament):
    account = get_user_model().objects.create_user(email="known@example.test")
    volunteer = VolunteerFactory(tournament=tournament, email="known@example.test")

    _assign(host_client, tournament, volunteer, JUDGE)

    volunteer.refresh_from_db()
    assert volunteer.user == account
    assert get_user_model().objects.filter(email__iexact="known@example.test").count() == 1


def test_staff_role_without_email_is_refused_and_nothing_is_saved(host_client, tournament):
    volunteer = VolunteerFactory(tournament=tournament, email="")
    custom = VolunteerRoleFactory(tournament=tournament, name="Desk")

    response = _assign(host_client, tournament, volunteer, JUDGE, custom.pk)

    assert response.status_code == 400
    assert response.json()["ok"] is False
    assert "email" in response.json()["message"]
    assert not VolunteerAssignment.objects.filter(volunteer=volunteer).exists()
    assert not StaffGrant.objects.filter(tournament=tournament, role=JUDGE).exists()


def test_custom_role_creates_no_grant(host_client, tournament):
    volunteer = VolunteerFactory(tournament=tournament)
    custom = VolunteerRoleFactory(tournament=tournament, name="Desk")

    assert _assign(host_client, tournament, volunteer, custom.pk).status_code == 200

    assert VolunteerAssignment.objects.filter(volunteer=volunteer, role=custom).exists()
    assert not StaffGrant.objects.filter(tournament=tournament).exists()
    volunteer.refresh_from_db()
    assert volunteer.user is None


def test_granting_in_users_and_roles_shows_as_held_on_the_volunteer_list(host_client, tournament):
    volunteer = VolunteerFactory(
        tournament=tournament,
        email="judy@example.test",
        user=get_user_model().objects.create_user(email="judy@example.test"),
    )

    host_client.post(
        _url("staff_roles", tournament),
        {"action": "grant", "email": "judy@example.test", "assignment": JUDGE},
    )

    assert _held(tournament, "judy@example.test") == {JUDGE}
    assert JUDGE in _listed_tokens(host_client, tournament, volunteer)
    assert not VolunteerAssignment.objects.filter(volunteer=volunteer).exists()
    detail = host_client.get(_url("volunteer_detail", tournament, pk=volunteer.pk))
    assert "Rescue judge" in detail.content.decode()


def test_revoking_in_users_and_roles_is_reflected_on_the_volunteer_list(host_client, tournament):
    volunteer = VolunteerFactory(tournament=tournament)
    _assign(host_client, tournament, volunteer, JUDGE)
    grant = StaffGrant.objects.get(tournament=tournament, role=JUDGE)

    host_client.post(
        _url("staff_roles", tournament), {"action": "revoke", "kind": "grant", "pk": grant.pk}
    )

    assert JUDGE not in _listed_tokens(host_client, tournament, volunteer)


def test_deleting_a_volunteer_leaves_their_staff_roles_with_the_account(host_client, tournament):
    volunteer = VolunteerFactory(tournament=tournament, email="judy@example.test")
    _assign(host_client, tournament, volunteer, JUDGE)

    host_client.post(_url("volunteer_delete", tournament, pk=volunteer.pk))

    assert _held(tournament, "judy@example.test") == {JUDGE}


def test_the_edit_form_ticks_every_held_role_and_saves_them_unchanged(host_client, tournament):
    volunteer = VolunteerFactory(tournament=tournament, email="judy@example.test")
    custom = VolunteerRoleFactory(tournament=tournament, name="Desk")
    _assign(host_client, tournament, volunteer, JUDGE, SCOREKEEPER, custom.pk)

    response = host_client.get(_url("volunteer_edit", tournament, pk=volunteer.pk))
    form = response.context["form"]
    assert set(form.fields["assigned_roles"].initial) == {JUDGE, SCOREKEEPER, str(custom.pk)}

    saved = host_client.post(
        _url("volunteer_edit", tournament, pk=volunteer.pk),
        _edit_form(volunteer, link_account="on", assigned_roles=[JUDGE, SCOREKEEPER, custom.pk]),
    )
    assert saved.status_code == 302
    assert _held(tournament, "judy@example.test") == {JUDGE, SCOREKEEPER}


def test_a_staff_role_without_a_login_account_is_a_form_error(host_client, tournament):
    volunteer = VolunteerFactory(tournament=tournament)

    response = host_client.post(
        _url("volunteer_edit", tournament, pk=volunteer.pk),
        _edit_form(volunteer, assigned_roles=[JUDGE]),
    )

    assert response.status_code == 400
    assert "Rescue judge" in response.context["form"].errors["link_account"][0]
    assert not StaffGrant.objects.filter(tournament=tournament).exists()


def test_linking_an_account_keeps_the_staff_roles_it_already_holds(host_client, tournament):
    """The form was rendered before the link, so it cannot show those roles."""
    staff = get_user_model().objects.create_user(email="staff@example.test")
    StaffGrant.objects.create(user=staff, tournament=tournament, role=JUDGE)
    volunteer = VolunteerFactory(tournament=tournament, email="staff@example.test")

    response = host_client.post(
        _url("volunteer_edit", tournament, pk=volunteer.pk),
        _edit_form(volunteer, link_account="on"),
    )

    assert response.status_code == 302, response.context and response.context["form"].errors
    assert _held(tournament, "staff@example.test") == {JUDGE}
    assert JUDGE in _listed_tokens(host_client, tournament, volunteer)


def _merge(host_client, tournament, role, key):
    return host_client.post(
        _url("volunteer_role_edit", tournament, pk=role.pk),
        {"league": role.league_id or "", "name": role.name, "position": 0, "merge_into": key},
        follow=True,
    )


def test_a_custom_role_is_replaced_by_the_built_in_role_for_its_holders(host_client, tournament):
    league = LeagueFactory(tournament=tournament)
    custom = VolunteerRoleFactory(tournament=tournament, league=league, name="Judge")
    holder = VolunteerFactory(tournament=tournament, email="merged@example.test")
    VolunteerAssignment.objects.create(volunteer=holder, role=custom)
    bystander = VolunteerFactory(tournament=tournament)

    response = _merge(host_client, tournament, custom, JUDGE)

    assert response.redirect_chain[-1][0] == _url("volunteer_setup", tournament)
    assert "replaced by Rescue judge" in str(list(response.context["messages"])[-1])
    assert not VolunteerRole.objects.filter(pk=custom.pk).exists()
    assert not VolunteerAssignment.objects.filter(volunteer=holder).exists()
    assert _held(tournament, "merged@example.test") == {JUDGE}
    assert JUDGE in _listed_tokens(host_client, tournament, holder)
    assert JUDGE not in _listed_tokens(host_client, tournament, bystander)
    assert any("merged@example.test" in message.to for message in mail.outbox)


def test_replacing_a_role_whose_holder_has_no_email_changes_nothing(host_client, tournament):
    custom = VolunteerRoleFactory(tournament=tournament, league=None, name="Judges")
    VolunteerAssignment.objects.create(
        volunteer=VolunteerFactory(tournament=tournament, email=""), role=custom
    )

    response = _merge(host_client, tournament, custom, JUDGE)

    assert response.status_code == 400
    assert VolunteerRole.objects.filter(pk=custom.pk).exists()
    assert VolunteerAssignment.objects.filter(role=custom).count() == 1
    assert not StaffGrant.objects.filter(tournament=tournament).exists()


def test_the_setup_page_lists_the_built_in_roles_read_only(host_client, tournament):
    custom = VolunteerRoleFactory(tournament=tournament, league=None, name="Desk")

    response = host_client.get(_url("volunteer_setup", tournament))

    body = response.content.decode()
    for label in ("Rescue judge", "Scorekeeper"):
        assert label in body
    assert [role.key for role in response.context["builtin_roles"]] == list(ROLES)
    assert list(response.context["volunteer_roles"]) == [custom]
    # Only the custom role has a delete link: the built-in ones are not stored.
    assert body.count("btn-outline-danger") == 1, "no past events exist, so one delete: custom"
    assert _url("volunteer_role_delete", tournament, pk=custom.pk) in body


def test_a_custom_role_cannot_be_named_like_a_built_in_role(host_client, tournament):
    response = host_client.post(
        _url("volunteer_role_create", tournament), {"name": "scorekeeper", "position": 0}
    )

    assert response.status_code == 400
    assert "built-in" in response.context["form"].errors["name"][0]
    assert not VolunteerRole.objects.filter(tournament=tournament).exists()


def _upload(*rows: dict):
    header = ",".join(COLUMN_ORDER)
    lines = [header]
    for row in rows:
        lines.append(",".join(f'"{row.get(column, "")}"' for column in COLUMN_ORDER))
    upload = io.BytesIO(("\n".join(lines) + "\n").encode("utf-8"))
    upload.name = "volunteers.csv"
    return upload


def _import(host_client, tournament, *rows):
    preview = host_client.post(_url("volunteer_import", tournament), {"csv_file": _upload(*rows)})
    host_client.post(_url("volunteer_import_confirm", tournament))
    return preview


def test_importing_a_new_volunteer_applies_built_in_roles(host_client, tournament):
    _import(
        host_client,
        tournament,
        {
            "first_name": "Judy",
            "last_name": "Judge",
            "email": "judy@example.test",
            "assigned_roles": "rescue JUDGE;Scorekeeper",
        },
    )

    assert _held(tournament, "judy@example.test") == {JUDGE, SCOREKEEPER}
    assert any("judy@example.test" in message.to for message in mail.outbox)


def test_importing_a_new_volunteer_with_a_staff_role_and_no_email_is_a_row_error(
    host_client, tournament
):
    preview = _import(
        host_client,
        tournament,
        {"first_name": "No", "last_name": "Email", "assigned_roles": "Rescue judge"},
    )

    assert preview.context["has_errors"] is True
    assert not Volunteer.objects.filter(tournament=tournament).exists()


def test_importing_a_league_qualified_built_in_label_is_a_row_error(host_client, tournament):
    LeagueFactory(tournament=tournament, name="Rescue", abbrev="RL")

    preview = _import(
        host_client,
        tournament,
        {
            "first_name": "A",
            "last_name": "B",
            "email": "a@example.test",
            "assigned_roles": "RL · Rescue judge",
        },
    )

    assert preview.context["has_errors"] is True
    assert not Volunteer.objects.filter(tournament=tournament).exists()


def test_importing_the_removed_referee_role_makes_a_custom_general_role(host_client, tournament):
    _import(
        host_client,
        tournament,
        {"first_name": "Rhea", "last_name": "Fairplay", "assigned_roles": "Referee"},
    )

    volunteer = Volunteer.objects.get(tournament=tournament)
    role = VolunteerRole.objects.get(tournament=tournament, name="Referee")
    assert role.league is None
    assert list(volunteer.assignments.values_list("role", flat=True)) == [role.pk]
    assert not StaffGrant.objects.filter(tournament=tournament).exists()
