"""Built-in volunteer roles: the app's own roles are held, not copied.

A staff role a volunteer holds is a StaffGrant on their login account; Referee is an active
referee on the roster. The volunteer pages address them by token (the role's key).
"""

import datetime
import io
import zoneinfo

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.urls import reverse

from core.csv_import_volunteer import COLUMN_ORDER
from core.models import StaffGrant, Volunteer, VolunteerAssignment, VolunteerRole
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    VolunteerFactory,
    VolunteerRoleFactory,
)
from soccer.models import Referee
from soccer.tests.factories import MatchFactory, MatchRefereeFactory

pytestmark = pytest.mark.django_db

JUDGE = "rescue.judge"
REFEREE = "soccer.referee"
FETCH = {"HTTP_X_REQUESTED_WITH": "fetch"}


def _url(name, tour, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tour.slug, **kwargs})


def _match(tournament):
    start = datetime.datetime.combine(
        tournament.start_date, datetime.time(9, 0), tzinfo=zoneinfo.ZoneInfo(tournament.timezone)
    )
    return MatchFactory(
        stage=StageFactory(league=LeagueFactory(tournament=tournament)),
        scheduled_start=start,
        duration=datetime.timedelta(minutes=25),
    )


def _assign(host_client, tournament, volunteer, *tokens):
    return host_client.post(
        _url("volunteer_inline_assign", tournament),
        {"row": [volunteer.pk], f"row_roles_{volunteer.pk}": [str(t) for t in tokens]},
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


def test_custom_role_creates_no_grant_and_no_referee(host_client, tournament):
    volunteer = VolunteerFactory(tournament=tournament)
    custom = VolunteerRoleFactory(tournament=tournament, name="Referee Coordinator")

    assert _assign(host_client, tournament, volunteer, custom.pk).status_code == 200

    assert VolunteerAssignment.objects.filter(volunteer=volunteer, role=custom).exists()
    assert not StaffGrant.objects.filter(tournament=tournament).exists()
    assert not Referee.objects.filter(tournament=tournament).exists()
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


def test_referee_role_puts_the_volunteer_on_the_referee_list(host_client, tournament):
    volunteer = VolunteerFactory(tournament=tournament, first_name="Rhea", last_name="Fairplay")

    assert _assign(host_client, tournament, volunteer, REFEREE).status_code == 200

    referee = Referee.objects.get(tournament=tournament)
    assert (referee.first_name, referee.last_name) == ("Rhea", "Fairplay")
    assert referee.volunteer == volunteer
    page = host_client.get(_url("referee_list", tournament))
    assert "Fairplay" in page.content.decode()
    assert not StaffGrant.objects.filter(tournament=tournament).exists()
    assert REFEREE in _listed_tokens(host_client, tournament, volunteer)


def test_referee_keeps_the_volunteers_login_account(host_client, tournament):
    account = get_user_model().objects.create_user(email="ref@example.test")
    volunteer = VolunteerFactory(tournament=tournament, user=account, email="ref@example.test")

    _assign(host_client, tournament, volunteer, REFEREE)

    assert Referee.objects.get(tournament=tournament).user == account


def test_renaming_the_volunteer_renames_the_referee(host_client, tournament):
    volunteer = VolunteerFactory(tournament=tournament, first_name="Rhea", last_name="Fairplay")
    _assign(host_client, tournament, volunteer, REFEREE)

    response = host_client.post(
        _url("volunteer_edit", tournament, pk=volunteer.pk),
        _edit_form(volunteer, first_name="Rhiannon", last_name="Whistle", assigned_roles=[REFEREE]),
    )

    assert response.status_code == 302, response.context and response.context["form"].errors
    referee = Referee.objects.get(tournament=tournament)
    assert (referee.first_name, referee.last_name) == ("Rhiannon", "Whistle")


def test_unticking_referee_deletes_a_referee_without_matches(host_client, tournament):
    volunteer = VolunteerFactory(tournament=tournament)
    _assign(host_client, tournament, volunteer, REFEREE)

    _assign(host_client, tournament, volunteer)

    assert not Referee.objects.filter(tournament=tournament).exists()


def test_unticking_referee_keeps_a_referee_with_matches_inactive(host_client, tournament):
    volunteer = VolunteerFactory(tournament=tournament)
    _assign(host_client, tournament, volunteer, REFEREE)
    referee = Referee.objects.get(volunteer=volunteer)
    MatchRefereeFactory(referee=referee, match=_match(tournament))

    assert _assign(host_client, tournament, volunteer).status_code == 200

    referee.refresh_from_db()
    assert referee.active is False
    assert REFEREE not in _listed_tokens(host_client, tournament, volunteer)


def test_reticking_referee_reactivates_the_kept_referee(host_client, tournament):
    volunteer = VolunteerFactory(tournament=tournament)
    _assign(host_client, tournament, volunteer, REFEREE)
    referee = Referee.objects.get(volunteer=volunteer)
    MatchRefereeFactory(referee=referee, match=_match(tournament))
    _assign(host_client, tournament, volunteer)

    _assign(host_client, tournament, volunteer, REFEREE)

    referee.refresh_from_db()
    assert referee.active is True
    assert Referee.objects.filter(tournament=tournament).count() == 1


def test_deleting_a_volunteer_takes_the_referee_off_the_roster(host_client, tournament):
    volunteer = VolunteerFactory(tournament=tournament)
    _assign(host_client, tournament, volunteer, REFEREE)

    response = host_client.post(_url("volunteer_delete", tournament, pk=volunteer.pk))

    assert response.status_code == 302
    assert not Volunteer.objects.filter(pk=volunteer.pk).exists()
    assert not Referee.objects.filter(tournament=tournament).exists()


def test_deleting_a_volunteer_keeps_a_referee_with_matches_inactive(host_client, tournament):
    volunteer = VolunteerFactory(tournament=tournament)
    _assign(host_client, tournament, volunteer, REFEREE)
    referee = Referee.objects.get(volunteer=volunteer)
    MatchRefereeFactory(referee=referee, match=_match(tournament))

    host_client.post(_url("volunteer_delete", tournament, pk=volunteer.pk))

    referee.refresh_from_db()
    assert referee.active is False


def test_deleting_a_volunteer_leaves_their_staff_roles_with_the_account(host_client, tournament):
    volunteer = VolunteerFactory(tournament=tournament, email="judy@example.test")
    _assign(host_client, tournament, volunteer, JUDGE)

    host_client.post(_url("volunteer_delete", tournament, pk=volunteer.pk))

    assert _held(tournament, "judy@example.test") == {JUDGE}


def test_the_edit_form_ticks_every_held_role_and_saves_them_unchanged(host_client, tournament):
    volunteer = VolunteerFactory(tournament=tournament, email="judy@example.test")
    custom = VolunteerRoleFactory(tournament=tournament, name="Desk")
    _assign(host_client, tournament, volunteer, JUDGE, REFEREE, custom.pk)

    response = host_client.get(_url("volunteer_edit", tournament, pk=volunteer.pk))
    form = response.context["form"]
    assert set(form.fields["assigned_roles"].initial) == {JUDGE, REFEREE, str(custom.pk)}

    saved = host_client.post(
        _url("volunteer_edit", tournament, pk=volunteer.pk),
        _edit_form(volunteer, link_account="on", assigned_roles=[JUDGE, REFEREE, custom.pk]),
    )
    assert saved.status_code == 302
    assert _held(tournament, "judy@example.test") == {JUDGE}
    assert Referee.objects.filter(volunteer=volunteer, active=True).exists()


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


def test_a_kept_referees_account_moves_to_the_volunteers_new_referee(host_client, tournament):
    account = get_user_model().objects.create_user(email="rhea@example.test")
    kept = Referee.objects.create(
        tournament=tournament, first_name="Rhea", last_name="Old", user=account
    )
    MatchRefereeFactory(referee=kept, match=_match(tournament))
    Referee.objects.filter(pk=kept.pk).update(active=False)
    volunteer = VolunteerFactory(tournament=tournament, email="rhea@example.test")
    _assign(host_client, tournament, volunteer, REFEREE)

    response = host_client.post(
        _url("volunteer_edit", tournament, pk=volunteer.pk),
        _edit_form(volunteer, link_account="on", assigned_roles=[REFEREE]),
    )

    assert response.status_code == 302, response.context and response.context["form"].errors
    assert Referee.objects.get(volunteer=volunteer).user == account
    kept.refresh_from_db()
    assert kept.user is None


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


def test_a_custom_role_can_be_replaced_by_referee(host_client, tournament):
    custom = VolunteerRoleFactory(tournament=tournament, league=None, name="Whistler")
    holder = VolunteerFactory(tournament=tournament, email="")
    VolunteerAssignment.objects.create(volunteer=holder, role=custom)

    _merge(host_client, tournament, custom, REFEREE)

    assert Referee.objects.filter(volunteer=holder, active=True).exists()
    assert not VolunteerRole.objects.filter(pk=custom.pk).exists()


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
    for label in ("Rescue judge", "Scorekeeper", "Referee"):
        assert label in body
    assert [role.key for role in response.context["builtin_roles"]][-1] == REFEREE
    assert list(response.context["volunteer_roles"]) == [custom]
    # Only the custom role has a delete link: the built-in ones are not stored.
    assert body.count("btn-outline-danger") == 1, "no past events exist, so one delete: custom"
    assert _url("volunteer_role_delete", tournament, pk=custom.pk) in body


def test_a_custom_role_cannot_be_named_like_a_built_in_role(host_client, tournament):
    response = host_client.post(
        _url("volunteer_role_create", tournament), {"name": "referee", "position": 0}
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
            "assigned_roles": "rescue JUDGE;Referee",
        },
    )

    volunteer = Volunteer.objects.get(email="judy@example.test")
    assert _held(tournament, "judy@example.test") == {JUDGE}
    assert Referee.objects.filter(volunteer=volunteer, active=True).exists()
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


def test_re_importing_a_referee_keeps_the_roster_name_in_step(host_client, tournament):
    volunteer = VolunteerFactory(
        tournament=tournament, external_id="9", first_name="Rhea", last_name="Fairplay"
    )
    _assign(host_client, tournament, volunteer, REFEREE)

    _import(
        host_client,
        tournament,
        {"id": "9", "first_name": "Rhea", "last_name": "Whistle", "email": volunteer.email},
    )

    referee = Referee.objects.get(volunteer=volunteer)
    assert referee.last_name == "Whistle"
    assert referee.active is True
