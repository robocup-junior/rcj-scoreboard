"""The referee role and the referee add-on (``soccer.Referee``) follow each other."""

import pytest
from django.core import mail
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.people.models import Person, Role, RoleAssignment
from core.people.service import assign_role, referee_role, unassign_role
from core.tests.factories import LeagueFactory, PersonFactory, StageFactory, UserFactory
from soccer.models import Referee
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory, report_match
from tests.helpers import give_permission, make_caller

pytestmark = pytest.mark.django_db


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def _match(league):
    import datetime
    import zoneinfo

    tournament = league.tournament
    start = datetime.datetime.combine(
        tournament.start_date, datetime.time(9, 0), tzinfo=zoneinfo.ZoneInfo(tournament.timezone)
    )
    return MatchFactory(
        stage=StageFactory(league=league),
        scheduled_start=start,
        duration=datetime.timedelta(minutes=25),
    )


def _play(match):
    report_match(match, 1, 0)


def test_assigning_referee_role_creates_referee(tournament):
    soccer = LeagueFactory(tournament=tournament, league_type="soccer")
    LeagueFactory(tournament=tournament, league_type="rescue")
    person = PersonFactory(tournament=tournament)
    host = make_caller("host", tournament)

    assert assign_role(person, referee_role(tournament), by=host) is True

    referee = Referee.objects.get(person=person)
    assert (referee.tournament, referee.active) == (tournament, True)
    assert list(referee.league_eligibilities.values_list("league_id", flat=True)) == [soccer.pk]


def test_a_league_referee_role_makes_a_referee_of_that_league(tournament):
    sir = LeagueFactory(tournament=tournament, league_type="soccer")
    LeagueFactory(tournament=tournament, league_type="soccer")
    role = Role.objects.create(
        tournament=tournament, league=sir, sport="soccer", name="Referee", is_referee=True
    )
    person = PersonFactory(tournament=tournament)

    assign_role(person, role, by=make_caller("host", tournament))

    eligible = person.referee.league_eligibilities.values_list("league_id", flat=True)
    assert list(eligible) == [sir.pk]


def test_assigning_the_role_again_reactivates_the_referee(tournament):
    referee = RefereeFactory(tournament=tournament, active=False)
    assign_role(referee.person, referee_role(tournament), by=make_caller("host", tournament))
    referee.refresh_from_db()
    assert referee.active is True
    assert Referee.objects.filter(person=referee.person).count() == 1


def test_removing_the_last_referee_role_deactivates_a_referee_without_matches_to_play(tournament):
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    host = make_caller("host", tournament)
    referee = RefereeFactory(tournament=tournament)
    played = MatchRefereeFactory(referee=referee, match=_match(league))
    _play(played.match)
    general = referee_role(tournament)
    league_role = Role.objects.create(
        tournament=tournament, league=league, sport="soccer", name="Referee", is_referee=True
    )
    for role in (general, league_role):
        assign_role(referee.person, role, by=host)

    unassign_role(referee.person, league_role, by=host)
    referee.refresh_from_db()
    assert referee.active is True  # still holds the general referee role

    unassign_role(referee.person, general, by=host)
    referee.refresh_from_db()
    assert referee.active is False
    assert referee.match_assignments.get() == played  # the matches stay


def test_the_last_referee_role_stays_while_matches_are_assigned(tournament):
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    referee = RefereeFactory(tournament=tournament)
    role = referee_role(tournament)
    assign_role(referee.person, role, by=make_caller("host", tournament))
    MatchRefereeFactory(referee=referee, match=_match(league))

    with pytest.raises(ValidationError, match=r"1 match\(es\) to play"):
        unassign_role(referee.person, role, by=make_caller("host", tournament))

    assert RoleAssignment.objects.filter(person=referee.person, role=role).exists()


def _held_referee_with_a_match(tournament):
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    referee = RefereeFactory(
        tournament=tournament, person__email="whistle@example.org", person__last_name="Whistle"
    )
    role = referee_role(tournament)
    assign_role(referee.person, role, by=make_caller("host", tournament))
    assignment = MatchRefereeFactory(referee=referee, match=_match(league))
    return referee.person, role, assignment


def _grid_post(client, tournament, person, roles):
    return client.post(
        _url("people_inline_assign", tournament),
        {
            "row": [person.pk],
            f"row_type_{person.pk}": "soccer",
            f"row_roles_{person.pk}": roles,
            f"shown_{person.pk}": [str(referee_role(tournament).pk)],
        },
        headers={"X-Requested-With": "fetch"},
    )


def test_the_grid_refuses_to_untick_referee_while_matches_are_assigned(client_for, tournament):
    person, role, assignment = _held_referee_with_a_match(tournament)
    client = client_for("host")

    response = _grid_post(client, tournament, person, [])

    assert response.status_code == 400
    assert "1 match(es) to play" in response.json()["message"]
    assert "Reassign" in response.json()["message"]
    assert RoleAssignment.objects.filter(person=person, role=role).exists()

    _play(assignment.match)
    assert _grid_post(client, tournament, person, []).json()["ok"] is True
    assert not RoleAssignment.objects.filter(person=person, role=role).exists()
    assert person.referee.__class__.objects.get(person=person).active is False


def test_the_peer_panel_never_takes_the_referee_role(client, tournament):
    """The Approved volunteers panel lists permission sets only: a referee who also holds one
    and unticks it keeps the referee role (it has no column there)."""
    person, role, _ = _held_referee_with_a_match(tournament)
    person.user = UserFactory(email=person.email)
    person.save()
    give_permission(person.user, tournament, "soccer.inspector")
    client.force_login(person.user)

    response = client.post(
        _url("people_peer_roles", tournament),
        {"user": person.user.pk, "roles": [], "roles_shown": ["soccer.inspector"]},
        headers={"X-Requested-With": "fetch"},
    )

    assert response.status_code == 200
    assert RoleAssignment.objects.filter(person=person, role=role).exists()


def test_the_person_form_refuses_to_untick_referee_while_matches_are_assigned(
    client_for, tournament
):
    person, role, assignment = _held_referee_with_a_match(tournament)
    client = client_for("host")
    data = {
        "first_name": person.first_name,
        "last_name": person.last_name,
        "email": person.email,
        "assigned_roles": [],
    }

    response = client.post(_url("person_edit", tournament, pk=person.pk), data)

    assert response.status_code == 400
    assert "1 match(es) to play" in " ".join(response.context["form"].errors["assigned_roles"])
    assert RoleAssignment.objects.filter(person=person, role=role).exists()

    _play(assignment.match)
    response = client.post(_url("person_edit", tournament, pk=person.pk), data)
    assert response.status_code == 302
    assert not RoleAssignment.objects.filter(person=person, role=role).exists()


def test_referee_form_creates_person_and_role(client_for, tournament):
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    response = client_for("host").post(
        _url("referee_create", tournament),
        {"first_name": "Ada", "last_name": "Lovelace", "active": True, "leagues": [league.pk]},
    )
    assert response.status_code == 302
    person = Person.objects.get(tournament=tournament, last_name="Lovelace")
    assert person.status == Person.Status.APPROVED
    assert person.referee.league_eligibilities.get().league == league
    assert RoleAssignment.objects.filter(person=person, role=referee_role(tournament)).exists()


def test_referee_form_takes_the_person_of_the_same_name(client_for, tournament):
    existing = PersonFactory(tournament=tournament, first_name="Ada", last_name="Lovelace")
    client_for("host").post(
        _url("referee_create", tournament),
        {"first_name": " ada", "last_name": "LOVELACE ", "active": True},
    )
    assert (
        Person.objects.filter(tournament=tournament).filter(last_name__iexact="lovelace").count()
        == 1
    )
    assert Referee.objects.get(tournament=tournament).person == existing


def test_referee_form_mails_the_referee_role_once(client_for, tournament):
    UserFactory(email="ada@example.org")
    client_for("host").post(
        _url("referee_create", tournament),
        {
            "first_name": "Ada",
            "last_name": "Lovelace",
            "active": True,
            "email": "ada@example.org",
            "grant_roles_shown": "1",
        },
    )
    mails = [m for m in mail.outbox if m.to == ["ada@example.org"]]
    assert len(mails) == 1
    assert "Referee" in mails[0].subject


def test_referee_import_matches_existing_person_by_email(client_for, tournament):
    existing = PersonFactory(tournament=tournament, email="ada@example.org")
    client = client_for("host")
    body = b"first_name,last_name,login_email\nAda,Lovelace,ada@example.org\n"
    client.post(_url("referee_import", tournament), {"file": SimpleUploadedFile("refs.csv", body)})
    client.post(
        _url("referee_import_confirm", tournament),
        {"preview_id": client.session[f"referee_import:{tournament.pk}"]["preview_id"]},
    )
    referee = Referee.objects.get(tournament=tournament)
    assert referee.person == existing
    assert RoleAssignment.objects.filter(person=existing, role=referee_role(tournament)).exists()


def test_referee_import_matches_existing_person_by_name(client_for, tournament):
    existing = PersonFactory(tournament=tournament, first_name="Ada", last_name="Lovelace")
    client = client_for("host")
    body = b"first_name,last_name\nada,lovelace\n"
    client.post(_url("referee_import", tournament), {"file": SimpleUploadedFile("refs.csv", body)})
    client.post(
        _url("referee_import_confirm", tournament),
        {"preview_id": client.session[f"referee_import:{tournament.pk}"]["preview_id"]},
    )
    assert Referee.objects.get(tournament=tournament).person == existing
    assert Person.objects.filter(tournament=tournament, last_name__iexact="lovelace").count() == 1


def test_deleting_a_referee_keeps_the_person_and_takes_the_role(client_for, tournament):
    referee = RefereeFactory(tournament=tournament)
    person = referee.person
    host = make_caller("host", tournament)
    assign_role(person, referee_role(tournament), by=host)
    response = client_for("host").post(_url("referee_delete", tournament, pk=referee.pk))
    assert response.status_code == 302
    assert not Referee.objects.filter(pk=referee.pk).exists()
    assert Person.objects.filter(pk=person.pk).exists()
    assert not person.assignments.exists()


def test_deleting_a_person_deletes_their_referee_without_matches(client_for, tournament):
    referee = RefereeFactory(tournament=tournament)
    response = client_for("host").post(_url("person_delete", tournament, pk=referee.person.pk))
    assert response.status_code == 302
    assert not Person.objects.filter(pk=referee.person.pk).exists()
    assert not Referee.objects.filter(pk=referee.pk).exists()


def test_deleting_a_person_whose_referee_has_matches_names_them(client_for, tournament):
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    referee = RefereeFactory(tournament=tournament)
    assignment = MatchRefereeFactory(referee=referee, match=_match(league))
    response = client_for("host").post(_url("person_delete", tournament, pk=referee.person.pk))
    assert response.status_code == 200
    error = response.context["delete_error"]
    assert str(assignment.match) in error and "referee" in error
    assert Referee.objects.filter(pk=referee.pk).exists()


def test_importing_the_referee_role_makes_a_referee_without_a_mail(client_for, tournament):
    from core.tests.factories import volunteer_csv
    from core.tests.volunteer_import_helpers import post_confirm

    league = LeagueFactory(tournament=tournament, league_type="soccer")
    role = referee_role(tournament)
    client = client_for("host")
    row = {
        "first_name": "Ada",
        "last_name": "Lovelace",
        "email": "ada@example.org",
        "assigned_roles": "Referee",
    }
    # The referee role is a staff role: confirming needs the staff tick.
    tournament.default_roles.clear()
    client.post(_url("people_import", tournament), {"csv_file": volunteer_csv(row)})
    post_confirm(client, tournament, {"confirm_staff": "on"})
    person = Person.objects.get(tournament=tournament, last_name="Lovelace")
    assert list(person.assignments.values_list("role", flat=True)) == [role.pk]
    assert person.referee.league_eligibilities.get().league == league
    assert not Role.objects.filter(tournament=tournament, name="Referee", is_referee=False).exists()
    # The referee role carries no permission set: no sign-in mail for it.
    assert not [m for m in mail.outbox if m.to == ["ada@example.org"]]


def test_the_volunteer_form_gives_the_referee_role_without_a_mail(client_for, tournament):
    referee_role(tournament)
    response = client_for("host").post(
        _url("person_create", tournament),
        {
            "first_name": "Ada",
            "last_name": "Lovelace",
            "email": "ada@example.org",
            "gender": "female",
            "age": "31",
            "country": "GB",
            "english_proficiency": "native",
            "notes": "",
            "preferences": "",
            "league_type": "",
            "assigned_roles": [str(referee_role(tournament).pk)],
            "link_account": "on",
        },
    )
    assert response.status_code == 302
    assert Referee.objects.filter(person__email="ada@example.org").exists()
    # The referee role carries no permission set: no sign-in mail for it.
    assert not [m for m in mail.outbox if m.to == ["ada@example.org"]]


def test_approving_a_referee_sends_only_the_approval_mail(client_for, tournament):
    from core.tests.factories import make_applicant

    applicant = make_applicant(tournament=tournament)
    client_for("host").post(
        _url("application_decide", tournament, pk=applicant.pk),
        {"decision": "approve", "roles_shown": "1", "roles": [referee_role(tournament).pk]},
    )
    assert Referee.objects.filter(person=applicant).exists()
    assert RoleAssignment.objects.filter(person=applicant, role=referee_role(tournament)).exists()
    mails = [m for m in mail.outbox if m.to == [applicant.user.email]]
    assert [m.subject for m in mails] == [f"You are a referee at {tournament.name}"]


def test_referee_form_with_an_unknown_email_takes_the_email_less_person_of_the_name(
    client_for, tournament
):
    existing = PersonFactory(
        tournament=tournament, first_name="Ada", last_name="Lovelace", email=""
    )
    client_for("host").post(
        _url("referee_create", tournament),
        {"first_name": "Ada", "last_name": "Lovelace", "active": True, "email": "ada@example.org"},
    )
    existing.refresh_from_db()
    assert Referee.objects.get(tournament=tournament).person == existing
    assert existing.email == "ada@example.org"
    assert Person.objects.filter(tournament=tournament).count() == 1


def test_referee_import_with_an_unknown_email_takes_the_email_less_person_of_the_name(
    client_for, tournament
):
    existing = PersonFactory(
        tournament=tournament, first_name="Ada", last_name="Lovelace", email=""
    )
    client = client_for("host")
    body = b"first_name,last_name,login_email\nAda,Lovelace,ada@example.org\n"
    client.post(_url("referee_import", tournament), {"file": SimpleUploadedFile("refs.csv", body)})
    client.post(
        _url("referee_import_confirm", tournament),
        {"preview_id": client.session[f"referee_import:{tournament.pk}"]["preview_id"]},
    )
    existing.refresh_from_db()
    assert Referee.objects.get(tournament=tournament).person == existing
    assert existing.email == "ada@example.org"


def _organizer_by_name(tournament):
    """An e-mail-less, account-less person holding a role a soccer committee cannot give."""
    from core.people.service import give_role, permission_role

    person = PersonFactory(tournament=tournament, first_name="Ada", last_name="Lovelace", email="")
    give_role(person, permission_role(tournament, "rescue.committee"))
    return person


def _committee_client(tournament):
    from django.test import Client

    from tests.helpers import give_permission

    user = UserFactory()
    give_permission(user, tournament, "soccer.committee")
    client = Client()
    client.force_login(user)
    return client


_FORM = {"first_name": "Ada", "last_name": "Lovelace", "active": True, "email": "ada@example.org"}


def test_a_committee_cannot_give_a_name_matched_organizer_an_email_by_form(tournament):
    person = _organizer_by_name(tournament)
    response = _committee_client(tournament).post(_url("referee_create", tournament), _FORM)
    assert "only an organizer" in str(response.context["form"].errors["email"])
    person.refresh_from_db()
    assert (person.email, person.user_id) == ("", None)
    assert not Referee.objects.exists()


def test_an_organizer_gives_a_name_matched_organizer_an_email_by_form(client_for, tournament):
    person = _organizer_by_name(tournament)
    client_for("host").post(_url("referee_create", tournament), _FORM)
    person.refresh_from_db()
    assert person.email == "ada@example.org"
    assert Referee.objects.get().person == person


def _import(client, tournament):
    body = b"first_name,last_name,login_email\nAda,Lovelace,ada@example.org\n"
    client.post(_url("referee_import", tournament), {"file": SimpleUploadedFile("refs.csv", body)})
    return client.post(
        _url("referee_import_confirm", tournament),
        {"preview_id": client.session[f"referee_import:{tournament.pk}"]["preview_id"]},
        follow=True,
    )


def test_a_committee_cannot_give_a_name_matched_organizer_an_email_by_import(tournament):
    person = _organizer_by_name(tournament)
    response = _import(_committee_client(tournament), tournament)
    assert b"only an organizer" in response.content
    person.refresh_from_db()
    assert (person.email, person.user_id) == ("", None)
    assert not Referee.objects.exists()


def test_an_organizer_gives_a_name_matched_organizer_an_email_by_import(client_for, tournament):
    person = _organizer_by_name(tournament)
    _import(client_for("host"), tournament)
    person.refresh_from_db()
    assert person.email == "ada@example.org"
    assert Referee.objects.get().person == person


def test_a_committee_cannot_make_a_name_matched_organizer_a_referee_without_an_email(tournament):
    person = _organizer_by_name(tournament)
    client = _committee_client(tournament)
    response = client.post(_url("referee_create", tournament), {**_FORM, "email": ""})
    assert "only an organizer" in str(response.context["form"].errors["email"])
    body = b"first_name,last_name\nAda,Lovelace\n"
    client.post(_url("referee_import", tournament), {"file": SimpleUploadedFile("refs.csv", body)})
    response = client.post(
        _url("referee_import_confirm", tournament),
        {"preview_id": client.session[f"referee_import:{tournament.pk}"]["preview_id"]},
        follow=True,
    )
    assert b"only an organizer" in response.content
    assert not Referee.objects.exists()
    assert not person.assignments.filter(role__is_referee=True).exists()
