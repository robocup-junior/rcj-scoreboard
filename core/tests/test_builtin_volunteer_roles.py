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
from core.models import StaffGrant, User, Volunteer, VolunteerAssignment, VolunteerRole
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
from core.tests.volunteer_import_helpers import post_confirm
from core.views.volunteer import _session_key_for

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


def _merge(host_client, tournament, role, key, confirmed=True):
    data = {"league": role.league_id or "", "name": role.name, "position": 0, "merge_into": key}
    if confirmed:
        data["confirm_replace"] = "1"
    return host_client.post(_url("volunteer_role_edit", tournament, pk=role.pk), data, follow=True)


def test_replacing_a_role_first_says_what_is_replaced_and_changes_nothing(host_client, tournament):
    custom = VolunteerRoleFactory(tournament=tournament, league=None, name="Judges")
    VolunteerAssignmentFactory(
        volunteer=VolunteerFactory(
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
    assert VolunteerRole.objects.filter(pk=custom.pk).exists()
    assert not StaffGrant.objects.filter(tournament=tournament).exists()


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
    post_confirm(host_client, tournament, {"confirm_staff": "on"})

    assert _held(tournament, "judy@example.test") == {JUDGE, SCOREKEEPER}
    assert any("judy@example.test" in message.to for message in mail.outbox)
    rhea = Volunteer.objects.get(tournament=tournament, first_name="Rhea")
    role = VolunteerRole.objects.get(tournament=tournament, name="Referee")
    assert role.league is None
    assert list(rhea.assignments.values_list("role", flat=True)) == [role.pk]
    assert StaffGrant.objects.filter(tournament=tournament).count() == 2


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


def test_a_staff_role_without_a_login_account_is_a_form_error(host_client, tournament):
    volunteer = VolunteerFactory(tournament=tournament)

    response = host_client.post(
        _url("volunteer_edit", tournament, pk=volunteer.pk),
        _edit_form(volunteer, assigned_roles=[JUDGE]),
    )

    assert response.status_code == 400
    assert "Rescue judge" in response.context["form"].errors["link_account"][0]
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
    assert body.count("btn-outline-danger") == 1, "no past tournaments exist, so one delete: custom"
    assert _url("volunteer_role_delete", tournament, pk=custom.pk) in body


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
    # The preview asks for this tick whenever the file grants staff roles.
    post_confirm(host_client, tournament, {"confirm_staff": "on"})
    return preview


def test_importing_a_new_volunteer_applies_built_in_roles(host_client, tournament):
    tournament.default_roles_excluded = list(
        ROLES
    )  # the defaults have their own tests (test_default_roles)
    tournament.save()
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


@pytest.fixture(autouse=True)
def no_default_roles(tournament):
    """These tests count the staff grants a file asks for; a default role (#413) would add
    its own to every new volunteer with an email."""
    tournament.default_roles_excluded = list(ROLES)
    tournament.save()


@pytest.fixture
def grants_only(monkeypatch):
    """Narrow what the caller may grant, as a role that may manage volunteers but not
    grant every staff role would: ``grants_only(SCOREKEEPER)``."""

    def narrow(*keys):
        monkeypatch.setattr(
            "core.scopes.grantable_roles", lambda _user, _tournament: [ROLES[k] for k in keys]
        )

    return narrow


def test_inline_assign_refuses_a_staff_role_the_caller_cannot_grant(
    host_client, tournament, grants_only
):
    grants_only(SCOREKEEPER)
    volunteer = VolunteerFactory(tournament=tournament, email="judy@example.test")

    response = _assign(host_client, tournament, volunteer, JUDGE)

    assert response.status_code == 400
    assert "You cannot give or take away Rescue judge" in response.json()["message"]
    assert not StaffGrant.objects.filter(tournament=tournament).exists()
    assert _assign(host_client, tournament, volunteer, SCOREKEEPER).status_code == 200
    assert _held(tournament, "judy@example.test") == {SCOREKEEPER}


def test_inline_assign_refuses_to_revoke_a_staff_role_the_caller_cannot_grant(
    host_client, tournament, grants_only
):
    volunteer = VolunteerFactory(tournament=tournament, email="judy@example.test")
    assert _assign(host_client, tournament, volunteer, JUDGE).status_code == 200
    grants_only(SCOREKEEPER)

    response = _assign(host_client, tournament, volunteer)

    assert response.status_code == 400
    assert _held(tournament, "judy@example.test") == {JUDGE}


def test_the_form_refuses_a_staff_role_the_caller_cannot_grant(
    host_client, tournament, grants_only
):
    grants_only()
    volunteer = VolunteerFactory(tournament=tournament, email="judy@example.test")

    response = host_client.post(
        _url("volunteer_edit", tournament, pk=volunteer.pk),
        _edit_form(volunteer, link_account="on", assigned_roles=[JUDGE]),
    )

    assert response.status_code == 400
    assert "You cannot give or take away Rescue judge" in str(
        response.context["form"].errors["assigned_roles"]
    )
    assert not StaffGrant.objects.filter(tournament=tournament).exists()


def test_import_preview_flags_a_staff_role_the_caller_cannot_grant(
    host_client, tournament, grants_only
):
    grants_only(SCOREKEEPER)
    preview = host_client.post(
        _url("volunteer_import", tournament),
        {
            "csv_file": _upload(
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
                    "assigned_roles": "Scorekeeper",
                },
            )
        },
    )

    judge_row, keeper_row = preview.context["rows"]
    assert judge_row.action == "error"
    assert "You cannot give or take away Rescue judge" in judge_row.errors["assigned_roles"]
    assert keeper_row.action == "create"


def test_import_confirm_rechecks_what_the_caller_may_grant(host_client, tournament, grants_only):
    row = {
        "first_name": "J",
        "last_name": "J",
        "email": "j@example.test",
        "assigned_roles": "Rescue judge",
    }
    host_client.post(_url("volunteer_import", tournament), {"csv_file": _upload(row)})
    grants_only()  # the caller lost the right between preview and confirm

    response = post_confirm(host_client, tournament, {"confirm_staff": "on"}, follow=True)

    assert "You cannot give or take away Rescue judge" in str(
        next(iter(response.context["messages"]))
    )
    assert not Volunteer.objects.filter(tournament=tournament).exists()
    assert not StaffGrant.objects.filter(tournament=tournament).exists()


def test_import_preview_counts_grants_accounts_and_emails(host_client, tournament):
    known = get_user_model().objects.create_user(email="known@example.test")
    StaffGrant.objects.create(user=known, tournament=tournament, role=JUDGE)
    preview = host_client.post(
        _url("volunteer_import", tournament),
        {
            "csv_file": _upload(
                {
                    "first_name": "N",
                    "last_name": "N",
                    "email": "new@example.test",
                    "assigned_roles": "Rescue judge;Scorekeeper",
                },
                {
                    "first_name": "K",
                    "last_name": "K",
                    "email": "known@example.test",
                    "assigned_roles": "Rescue judge;Scorekeeper",
                },
                {"first_name": "C", "last_name": "C", "assigned_roles": "Registration Desk"},
            )
        },
    )

    summary = preview.context["summary"]
    # new@: two grants and a new account; known@ already holds Rescue judge.
    assert (summary["staff_grants"], summary["new_accounts"], summary["emails"]) == (3, 1, 3)
    body = preview.content.decode()
    assert "3 staff roles granted" in body
    assert "1 sign-in account created" in body
    assert "3 emails sent" in body
    assert 'name="confirm_staff"' in body
    assert 'id="import-go" disabled' in body


def test_import_confirm_without_the_staff_tick_changes_nothing_and_keeps_the_preview(
    host_client, tournament
):
    row = {
        "first_name": "J",
        "last_name": "J",
        "email": "j@example.test",
        "assigned_roles": "Rescue judge",
    }
    host_client.post(_url("volunteer_import", tournament), {"csv_file": _upload(row)})
    mail.outbox.clear()

    refused = post_confirm(host_client, tournament)

    assert refused.status_code == 400
    assert "Tick the box" in refused.content.decode()
    assert not Volunteer.objects.filter(tournament=tournament).exists()
    assert not get_user_model().objects.filter(email="j@example.test").exists()
    assert mail.outbox == []

    post_confirm(host_client, tournament, {"confirm_staff": "on"})
    assert _held(tournament, "j@example.test") == {JUDGE}
    assert len(mail.outbox) == 1


def _confirm_asks_for_the_tick_then_imports(host_client, tournament, email):
    """An unticked confirm that would grant a role writes and mails nothing, shows the box
    with the real counts and keeps the stash; the ticked retry imports."""
    mail.outbox.clear()
    refused = post_confirm(host_client, tournament)

    assert refused.status_code == 400
    body = refused.content.decode()
    assert "Tick the box" in body
    assert 'name="confirm_staff"' in body
    assert "1 staff role granted" in body
    assert _held(tournament, email) == set()
    assert not Volunteer.objects.filter(tournament=tournament, email=email).exists()
    assert mail.outbox == []

    post_confirm(host_client, tournament, {"confirm_staff": "on"})
    assert _held(tournament, email) == {JUDGE}
    assert len(mail.outbox) == 1


def test_import_confirm_asks_again_when_a_grant_was_revoked_after_the_preview(
    host_client, tournament
):
    known = get_user_model().objects.create_user(email="known@example.test")
    grant = StaffGrant.objects.create(user=known, tournament=tournament, role=JUDGE)
    row = {
        "first_name": "K",
        "last_name": "K",
        "email": "known@example.test",
        "assigned_roles": "Rescue judge",
    }
    preview = host_client.post(_url("volunteer_import", tournament), {"csv_file": _upload(row)})
    # Already held, so the preview grants nothing and asks for no tick.
    assert preview.context["summary"]["staff_grants"] == 0
    assert 'name="confirm_staff"' not in preview.content.decode()
    grant.delete()

    _confirm_asks_for_the_tick_then_imports(host_client, tournament, "known@example.test")


def test_import_confirm_asks_for_the_tick_on_a_stash_saved_before_the_counts(
    host_client, tournament
):
    row = {
        "first_name": "J",
        "last_name": "J",
        "email": "j@example.test",
        "assigned_roles": "Rescue judge",
    }
    host_client.post(_url("volunteer_import", tournament), {"csv_file": _upload(row)})
    session = host_client.session
    key = f"volunteer_import:{tournament.pk}"
    stash = session[key]
    for count in ("staff_grants", "new_accounts", "emails"):
        del stash["summary"][count]
    session[key] = stash
    session.save()

    _confirm_asks_for_the_tick_then_imports(host_client, tournament, "j@example.test")


def test_import_without_staff_roles_needs_no_tick(host_client, tournament):
    preview = host_client.post(
        _url("volunteer_import", tournament),
        {"csv_file": _upload({"first_name": "C", "last_name": "C", "assigned_roles": "Desk"})},
    )
    assert 'name="confirm_staff"' not in preview.content.decode()
    post_confirm(host_client, tournament)
    assert Volunteer.objects.filter(tournament=tournament).count() == 1


def test_confirm_from_an_older_preview_tab_imports_nothing_and_shows_the_newest_preview(
    host_client, tournament
):
    old = {"first_name": "Old", "last_name": "Tab", "email": "old@example.test"}
    new = {
        "first_name": "New",
        "last_name": "Tab",
        "email": "new@example.test",
        "assigned_roles": "Rescue judge",
    }
    url = _url("volunteer_import", tournament)
    host_client.post(url, {"csv_file": _upload(old)})
    old_id = host_client.session[_session_key_for(tournament)]["preview_id"]
    preview = host_client.post(url, {"csv_file": _upload(new)})
    new_id = host_client.session[_session_key_for(tournament)]["preview_id"]
    assert old_id != new_id
    assert f'name="preview_id" value="{new_id}"' in preview.content.decode()
    mail.outbox.clear()

    stale = host_client.post(
        _url("volunteer_import_confirm", tournament),
        {"preview_id": old_id, "confirm_staff": "on"},
    )

    assert stale.status_code == 400
    body = stale.content.decode()
    assert "out of date" in body
    assert "new@example.test" in body
    assert f'name="preview_id" value="{new_id}"' in body
    assert not Volunteer.objects.filter(tournament=tournament).exists()
    assert not get_user_model().objects.filter(email="new@example.test").exists()
    assert mail.outbox == []

    # The newest preview still confirms.
    post_confirm(host_client, tournament, {"confirm_staff": "on"})
    assert _held(tournament, "new@example.test") == {JUDGE}
    assert not Volunteer.objects.filter(email="old@example.test").exists()


def test_confirm_without_a_preview_id_is_refused(host_client, tournament):
    row = {"first_name": "A", "last_name": "B", "email": "a@example.test"}
    host_client.post(_url("volunteer_import", tournament), {"csv_file": _upload(row)})
    refused = host_client.post(_url("volunteer_import_confirm", tournament))
    assert refused.status_code == 400
    assert not Volunteer.objects.filter(tournament=tournament).exists()
