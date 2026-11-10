"""Built-in volunteer roles: the app's own roles are held, not copied.

A staff role a volunteer holds is a StaffGrant on their login account. The volunteer pages
address it by token (the role's key).
"""

import pytest
from django.core import mail
from django.urls import reverse

from core.models import StaffGrant, User, Volunteer, VolunteerAssignment, VolunteerRole
from core.tests.factories import (
    LeagueFactory,
    StaffGrantFactory,
    UserFactory,
    VolunteerAssignmentFactory,
    VolunteerFactory,
    VolunteerRoleFactory,
    volunteer_csv,
)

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


def test_ticking_a_staff_role_grants_it_to_the_volunteers_account_and_unticking_revokes(
    host_client, tournament
):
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

    assert _assign(host_client, tournament, volunteer).status_code == 200

    assert _held(tournament, "judy@example.test") == set()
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
    account = UserFactory(email="known@example.test")
    volunteer = VolunteerFactory(tournament=tournament, email="known@example.test")

    _assign(host_client, tournament, volunteer, JUDGE)

    volunteer.refresh_from_db()
    assert volunteer.user == account
    assert User.objects.filter(email__iexact="known@example.test").count() == 1


def test_staff_role_without_email_is_refused_and_nothing_is_saved(host_client, tournament):
    volunteer = VolunteerFactory(tournament=tournament, email="")
    custom = VolunteerRoleFactory(tournament=tournament, name="Desk")

    response = _assign(host_client, tournament, volunteer, JUDGE, custom.pk)

    assert response.status_code == 400
    assert response.json()["ok"] is False
    assert not VolunteerAssignment.objects.filter(volunteer=volunteer).exists()
    assert not StaffGrant.objects.filter(tournament=tournament, role=JUDGE).exists()


def test_custom_role_creates_no_grant_and_no_account_link(host_client, tournament):
    volunteer = VolunteerFactory(tournament=tournament)
    custom = VolunteerRoleFactory(tournament=tournament, name="Desk")

    assert _assign(host_client, tournament, volunteer, custom.pk).status_code == 200

    assert VolunteerAssignment.objects.filter(volunteer=volunteer, role=custom).exists()
    assert not StaffGrant.objects.filter(tournament=tournament).exists()
    volunteer.refresh_from_db()
    assert volunteer.user is None


def test_grants_made_in_users_and_roles_follow_on_the_volunteer_list(host_client, tournament):
    volunteer = VolunteerFactory(
        tournament=tournament,
        email="judy@example.test",
        user=UserFactory(email="judy@example.test"),
    )

    host_client.post(
        _url("staff_roles", tournament),
        {"action": "grant", "email": "judy@example.test", "assignment": JUDGE},
    )

    assert _held(tournament, "judy@example.test") == {JUDGE}
    assert JUDGE in _listed_tokens(host_client, tournament, volunteer)
    assert not VolunteerAssignment.objects.filter(volunteer=volunteer).exists()

    grant = StaffGrant.objects.get(tournament=tournament, role=JUDGE)
    host_client.post(
        _url("staff_roles", tournament), {"action": "revoke", "kind": "grant", "pk": grant.pk}
    )

    assert JUDGE not in _listed_tokens(host_client, tournament, volunteer)


def test_deleting_a_volunteer_leaves_their_staff_roles_with_the_account(host_client, tournament):
    volunteer = VolunteerFactory(
        tournament=tournament, email="judy@example.test", staff_roles=[JUDGE]
    )

    host_client.post(_url("volunteer_delete", tournament, pk=volunteer.pk))

    assert _held(tournament, "judy@example.test") == {JUDGE}


def test_the_edit_form_ticks_every_held_role_and_saves_them_unchanged(host_client, tournament):
    volunteer = VolunteerFactory(
        tournament=tournament, email="judy@example.test", staff_roles=[JUDGE, SCOREKEEPER]
    )
    custom = VolunteerAssignmentFactory(volunteer=volunteer).role

    response = host_client.get(_url("volunteer_edit", tournament, pk=volunteer.pk))
    form = response.context["form"]
    assert set(form.fields["assigned_roles"].initial) == {JUDGE, SCOREKEEPER, str(custom.pk)}

    saved = host_client.post(
        _url("volunteer_edit", tournament, pk=volunteer.pk),
        _edit_form(volunteer, link_account="on", assigned_roles=[JUDGE, SCOREKEEPER, custom.pk]),
    )
    assert saved.status_code == 302
    assert _held(tournament, "judy@example.test") == {JUDGE, SCOREKEEPER}


def test_linking_an_account_keeps_the_staff_roles_it_already_holds(host_client, tournament):
    """The form was rendered before the link, so it cannot show those roles."""
    StaffGrantFactory(
        user=UserFactory(email="staff@example.test"), tournament=tournament, role=JUDGE
    )
    volunteer = VolunteerFactory(tournament=tournament, email="staff@example.test")

    response = host_client.post(
        _url("volunteer_edit", tournament, pk=volunteer.pk),
        _edit_form(volunteer, link_account="on"),
    )

    assert response.status_code == 302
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
    VolunteerAssignmentFactory(volunteer=holder, role=custom)
    bystander = VolunteerFactory(tournament=tournament)

    response = _merge(host_client, tournament, custom, JUDGE)

    assert response.redirect_chain[-1][0] == _url("volunteer_setup", tournament)
    assert not VolunteerRole.objects.filter(pk=custom.pk).exists()
    assert not VolunteerAssignment.objects.filter(volunteer=holder).exists()
    assert _held(tournament, "merged@example.test") == {JUDGE}
    assert JUDGE in _listed_tokens(host_client, tournament, holder)
    assert JUDGE not in _listed_tokens(host_client, tournament, bystander)
    assert any("merged@example.test" in message.to for message in mail.outbox)


def test_replacing_a_role_whose_holder_has_no_email_changes_nothing(host_client, tournament):
    custom = VolunteerRoleFactory(tournament=tournament, league=None, name="Judges")
    VolunteerAssignmentFactory(
        volunteer=VolunteerFactory(tournament=tournament, email=""), role=custom
    )

    response = _merge(host_client, tournament, custom, JUDGE)

    assert response.status_code == 400
    assert VolunteerRole.objects.filter(pk=custom.pk).exists()
    assert VolunteerAssignment.objects.filter(role=custom).count() == 1
    assert not StaffGrant.objects.filter(tournament=tournament).exists()


def test_importing_applies_built_in_roles_but_a_removed_one_becomes_a_custom_role(
    host_client, tournament
):
    upload = volunteer_csv(
        {
            "first_name": "Judy",
            "last_name": "Judge",
            "email": "judy@example.test",
            "assigned_roles": "rescue JUDGE;Scorekeeper",
        },
        {"first_name": "Rhea", "last_name": "Fairplay", "assigned_roles": "Referee"},
    )
    host_client.post(_url("volunteer_import", tournament), {"csv_file": upload})
    host_client.post(_url("volunteer_import_confirm", tournament))

    assert _held(tournament, "judy@example.test") == {JUDGE, SCOREKEEPER}
    assert any("judy@example.test" in message.to for message in mail.outbox)
    rhea = Volunteer.objects.get(tournament=tournament, first_name="Rhea")
    role = VolunteerRole.objects.get(tournament=tournament, name="Referee")
    assert role.league is None
    assert list(rhea.assignments.values_list("role", flat=True)) == [role.pk]
    assert StaffGrant.objects.filter(tournament=tournament).count() == 2
