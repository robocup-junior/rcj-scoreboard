"""Referee import views: the notify consent and login email columns."""

import pytest
from django.test import Client

from core.models import Person
from core.tests.factories import LeagueFactory, UserFactory
from core.tests.referee_import_views_helpers import _confirm, _flash, _upload
from soccer.tests.factories import (
    RefereeFactory,
)
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db


# --- notify consent column (#184) -----------------------------------------------------------


def _consent_upload(host_client, tournament, *rows):
    return _upload(host_client, tournament, *rows, header="first_name,last_name,notify_consent")


def test_notify_consent_yes_records_a_csv_consent_for_a_referee_with_a_login_email(
    host_client, tournament
):
    from core.models import NotificationOptIn

    mia = RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        person__email="mia@example.test",
    )
    response = _consent_upload(host_client, tournament, "Mia,Schulz,yes")
    assert "schedule emails" in response.content.decode()
    _confirm(host_client, tournament, confirm_overwrite="on")
    row = NotificationOptIn.objects.get(email="mia@example.test")
    assert row.source == "host" and row.recorded_by is not None and row.active
    assert "notify_consent" in row.consent_note
    mia.refresh_from_db()


def test_notify_consent_without_a_login_email_warns_and_records_nothing(host_client, tournament):
    from core.models import NotificationOptIn

    RefereeFactory(tournament=tournament, person__first_name="Mia", person__last_name="Schulz")
    response = _consent_upload(host_client, tournament, "Mia,Schulz,yes", "New,Person,yes")
    assert response.content.decode().count("has no sign-in email") == 2
    _confirm(host_client, tournament, confirm_overwrite="on")
    assert not NotificationOptIn.objects.exists()


def test_notify_consent_no_or_blank_changes_nothing_and_junk_is_an_error(host_client, tournament):
    from core.models import NotificationOptIn

    RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        person__email="mia@example.test",
    )
    response = _consent_upload(host_client, tournament, "Mia,Schulz,no", "Tim,Roth,maybe")
    assert "Not a yes/no value" in response.content.decode()
    _consent_upload(host_client, tournament, "Mia,Schulz,")
    assert not NotificationOptIn.objects.exists()


# --- login email column (#410 behaviour, #184) ---------------------------------------------


def _login_upload(host_client, tournament, *rows):
    return _upload(
        host_client,
        tournament,
        *rows,
        header="first_name,last_name,login_email,notify_consent",
    )


def test_login_email_column_sets_the_login_email_and_notify_consent_applies_to_new_rows(
    host_client, tournament
):
    from core.models import NotificationOptIn

    account = UserFactory(email="mia@example.test")
    response = _login_upload(
        host_client,
        tournament,
        "Mia,Schulz,Mia@Example.test,yes",
        "Tim,Roth,tim@example.test,",
        "Eva,Berg,,",
    )
    assert response.status_code == 200 and "Not an email" not in response.content.decode()
    _confirm(host_client, tournament)
    mia = Person.objects.get(first_name="Mia")
    assert mia.email == "mia@example.test" and mia.user == account
    tim = Person.objects.get(first_name="Tim")
    assert tim.email == "tim@example.test" and tim.user is None
    assert Person.objects.get(first_name="Eva").email == ""
    row = NotificationOptIn.objects.get()
    assert row.email == "mia@example.test" and row.source == "host" and row.recorded_by


def test_an_aborted_import_mails_nobody_and_a_committed_one_mails_each_referee(
    host_client, tournament, mailoutbox, monkeypatch
):
    from core.views import referee_import

    rows = ("Mia,Schulz,mia@example.test,", "Tim,Roth,tim@example.test,")
    sync_children = referee_import.RefereeImportConfirmView.sync_children

    def abort_at_tim(referee, *args, **kwargs):
        if referee.person.first_name == "Tim":
            raise referee_import._ImportAborted("stop")
        return sync_children(referee, *args, **kwargs)

    view = referee_import.RefereeImportConfirmView
    monkeypatch.setattr(view, "sync_children", staticmethod(abort_at_tim))
    _login_upload(host_client, tournament, *rows)
    response = _confirm(host_client, tournament)
    assert "No rows were committed" in " ".join(_flash(response))
    assert mailoutbox == []

    monkeypatch.undo()
    _login_upload(host_client, tournament, *rows)
    _confirm(host_client, tournament)
    assert sorted(mail.to[0] for mail in mailoutbox) == ["mia@example.test", "tim@example.test"]


def test_login_email_is_validated_and_unique(host_client, tournament):
    RefereeFactory(
        tournament=tournament,
        person__first_name="Old",
        person__last_name="Ref",
        person__email="x@example.test",
    )
    response = _login_upload(
        host_client,
        tournament,
        "A,One,bad-address,",
        "B,Two,x@example.test,",
        "C,Three,dup@example.test,",
        "D,Four,dup@example.test,",
    )
    html = response.content.decode()
    assert "Not an email address" in html
    assert "Already the sign-in email of another referee" in html
    assert "Also the sign-in email of row" in html


def test_login_email_overwrite_shows_the_change_and_blank_clears_but_absent_keeps(
    host_client, tournament
):
    mia = RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        person__email="old@example.test",
    )
    response = _login_upload(host_client, tournament, "Mia,Schulz,new@example.test,")
    assert "old@example.test → new@example.test" in response.content.decode()
    _confirm(host_client, tournament, confirm_overwrite="on")
    mia.person.refresh_from_db()
    assert mia.person.email == "new@example.test"
    _upload(host_client, tournament, "Mia,Schulz,yes", header="first_name,last_name,active")
    _confirm(host_client, tournament, confirm_overwrite="on")
    mia.person.refresh_from_db()
    assert mia.person.email == "new@example.test"
    _login_upload(host_client, tournament, "Mia,Schulz,,")
    _confirm(host_client, tournament, confirm_overwrite="on")
    mia.person.refresh_from_db()
    assert mia.person.email == "" and mia.person.user is None


# --- V2-5: a re-import never re-activates an opt-out --------------------------------------


def test_a_csv_yes_never_reactivates_an_address_that_opted_out(host_client, tournament):
    from django.utils import timezone

    from core.models import NotificationOptIn, OutboundEmail

    RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        person__email="mia@example.test",
    )
    optin = NotificationOptIn.objects.create(
        tournament=tournament,
        email="mia@example.test",
        source="self",
        opted_out_at=timezone.now(),
    )
    response = _consent_upload(host_client, tournament, "Mia,Schulz,yes")
    assert "opted out" in response.content.decode()
    _confirm(host_client, tournament, confirm_overwrite="on")
    optin.refresh_from_db()
    assert not optin.active and optin.source == "self"
    assert not OutboundEmail.objects.filter(kind="welcome").exists()


# --- V2-7: a blank login email does not unlink a linked account without the tick ----------


def test_blank_login_email_keeps_a_linked_account_without_the_unlink_tick(host_client, tournament):
    account = UserFactory(email="mia@example.test")
    mia = RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        person__email="mia@example.test",
        person__user=account,
    )
    response = _login_upload(host_client, tournament, "Mia,Schulz,,")
    assert "would be unlinked" in response.content.decode()
    _confirm(host_client, tournament, confirm_overwrite="on")
    mia.person.refresh_from_db()
    assert mia.person.user == account and mia.person.email == "mia@example.test"


def test_the_unlink_tick_unlinks_the_account(host_client, tournament):
    account = UserFactory(email="mia@example.test")
    mia = RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        person__email="mia@example.test",
        person__user=account,
    )
    _login_upload(host_client, tournament, "Mia,Schulz,,")
    _confirm(host_client, tournament, confirm_overwrite="on", confirm_unlink="on")
    mia.person.refresh_from_db()
    assert mia.person.user is None and mia.person.email == ""


def test_a_committee_cannot_unlink_someone_holding_a_hosts_roles(tournament):
    """A blank cell unlinks the account like a changed e-mail would: the same gate."""
    from core.people.service import give_role, permission_role

    chair = UserFactory()
    give_permission(chair, tournament, "soccer.committee")
    client = Client()
    client.force_login(chair)
    account = UserFactory(email="mia@example.test")
    mia = RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        person__email="mia@example.test",
        person__user=account,
    )
    give_role(mia.person, permission_role(tournament, "rescue.committee"))
    _login_upload(client, tournament, "Mia,Schulz,,")
    response = _confirm(client, tournament, confirm_overwrite="on", confirm_unlink="on")

    [message] = _flash(response)
    assert "only an organizer can change their sign-in email" in message
    mia.person.refresh_from_db()
    assert mia.person.user == account and mia.person.email == "mia@example.test"


def _reviewing_referee(tournament):
    """A linked referee holding the soccer reviewer role, so their account holds reviewer rows."""
    from core.people.service import give_role, permission_role

    LeagueFactory(tournament=tournament, league_type="soccer", abbrev="SRV")
    account = UserFactory(email="mia@example.test")
    mia = RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        person__email="mia@example.test",
        person__user=account,
    )
    give_role(mia.person, permission_role(tournament, "soccer.reviewer"))
    return mia, account


@pytest.mark.parametrize("cell", ["", "fresh@example.test"])
def test_a_row_that_would_unlink_a_reviewer_is_refused(host_client, tournament, cell):
    """I4 (Ruling AL): a cleared e-mail or one with no account yet would drop their review
    assignments; the import names the person and leaves it to the referee form."""
    from documents.models import Reviewer

    mia, account = _reviewing_referee(tournament)
    _login_upload(host_client, tournament, f"Mia,Schulz,{cell},")
    response = _confirm(host_client, tournament, confirm_overwrite="on", confirm_unlink="on")

    [message] = _flash(response)
    assert message == (
        "Import aborted: Mia Schulz reviews documents with their sign-in account, which this "
        "row would remove. Change their e-mail on the referee form instead. No rows were "
        "committed."
    )
    mia.person.refresh_from_db()
    assert mia.person.user == account and mia.person.email == "mia@example.test"
    assert Reviewer.objects.filter(user=account).exists()


def test_a_row_moving_a_reviewer_to_an_existing_account_moves_the_reviewer_rows(
    host_client, tournament
):
    from documents.models import Reviewer

    mia, account = _reviewing_referee(tournament)
    new = UserFactory(email="new@example.test")
    _login_upload(host_client, tournament, "Mia,Schulz,new@example.test,")
    _confirm(host_client, tournament, confirm_overwrite="on")

    mia.person.refresh_from_db()
    assert mia.person.user == new
    assert not Reviewer.objects.filter(user=account).exists()
    assert Reviewer.objects.filter(user=new).exists()


def test_a_blank_cell_for_an_unlinked_referee_needs_no_tick(host_client, tournament):
    mia = RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        person__email="old@example.test",
    )
    response = _login_upload(host_client, tournament, "Mia,Schulz,,")
    assert "would be unlinked" not in response.content.decode()
    _confirm(host_client, tournament, confirm_overwrite="on")
    mia.person.refresh_from_db()
    assert mia.person.email == ""
