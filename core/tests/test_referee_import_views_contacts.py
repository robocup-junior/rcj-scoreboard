"""Referee import views: the notify consent and login email columns."""

import pytest

from core.tests.factories import UserFactory
from core.tests.referee_import_views_helpers import _confirm, _upload
from soccer.models import Referee
from soccer.tests.factories import (
    RefereeFactory,
)

pytestmark = pytest.mark.django_db


# --- notify consent column (#184) -----------------------------------------------------------


def _consent_upload(host_client, tournament, *rows):
    return _upload(host_client, tournament, *rows, header="first_name,last_name,notify_consent")


def test_notify_consent_yes_records_a_csv_consent_for_a_referee_with_a_login_email(
    host_client, tournament
):
    from core.models import NotificationOptIn

    mia = RefereeFactory(
        tournament=tournament, first_name="Mia", last_name="Schulz", login_email="mia@example.test"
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

    RefereeFactory(tournament=tournament, first_name="Mia", last_name="Schulz")
    response = _consent_upload(host_client, tournament, "Mia,Schulz,yes", "New,Person,yes")
    assert response.content.decode().count("has no sign-in email") == 2
    _confirm(host_client, tournament, confirm_overwrite="on")
    assert not NotificationOptIn.objects.exists()


def test_notify_consent_no_or_blank_changes_nothing_and_junk_is_an_error(host_client, tournament):
    from core.models import NotificationOptIn

    RefereeFactory(
        tournament=tournament, first_name="Mia", last_name="Schulz", login_email="mia@example.test"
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
    mia = Referee.objects.get(first_name="Mia")
    assert mia.login_email == "mia@example.test" and mia.user == account
    tim = Referee.objects.get(first_name="Tim")
    assert tim.login_email == "tim@example.test" and tim.user is None
    assert Referee.objects.get(first_name="Eva").login_email == ""
    row = NotificationOptIn.objects.get()
    assert row.email == "mia@example.test" and row.source == "host" and row.recorded_by


def test_login_email_is_validated_and_unique(host_client, tournament):
    RefereeFactory(
        tournament=tournament, first_name="Old", last_name="Ref", login_email="x@example.test"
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
        tournament=tournament, first_name="Mia", last_name="Schulz", login_email="old@example.test"
    )
    response = _login_upload(host_client, tournament, "Mia,Schulz,new@example.test,")
    assert "old@example.test → new@example.test" in response.content.decode()
    _confirm(host_client, tournament, confirm_overwrite="on")
    mia.refresh_from_db()
    assert mia.login_email == "new@example.test"
    _upload(host_client, tournament, "Mia,Schulz,yes", header="first_name,last_name,active")
    _confirm(host_client, tournament, confirm_overwrite="on")
    mia.refresh_from_db()
    assert mia.login_email == "new@example.test"
    _login_upload(host_client, tournament, "Mia,Schulz,,")
    _confirm(host_client, tournament, confirm_overwrite="on")
    mia.refresh_from_db()
    assert mia.login_email == "" and mia.user is None


# --- V2-5: a re-import never re-activates an opt-out --------------------------------------


def test_a_csv_yes_never_reactivates_an_address_that_opted_out(host_client, tournament):
    from django.utils import timezone

    from core.models import NotificationOptIn, OutboundEmail

    RefereeFactory(
        tournament=tournament, first_name="Mia", last_name="Schulz", login_email="mia@example.test"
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
        first_name="Mia",
        last_name="Schulz",
        login_email="mia@example.test",
        user=account,
    )
    response = _login_upload(host_client, tournament, "Mia,Schulz,,")
    assert "would be unlinked" in response.content.decode()
    _confirm(host_client, tournament, confirm_overwrite="on")
    mia.refresh_from_db()
    assert mia.user == account and mia.login_email == "mia@example.test"


def test_the_unlink_tick_unlinks_the_account(host_client, tournament):
    account = UserFactory(email="mia@example.test")
    mia = RefereeFactory(
        tournament=tournament,
        first_name="Mia",
        last_name="Schulz",
        login_email="mia@example.test",
        user=account,
    )
    _login_upload(host_client, tournament, "Mia,Schulz,,")
    _confirm(host_client, tournament, confirm_overwrite="on", confirm_unlink="on")
    mia.refresh_from_db()
    assert mia.user is None and mia.login_email == ""


def test_a_blank_cell_for_an_unlinked_referee_needs_no_tick(host_client, tournament):
    mia = RefereeFactory(
        tournament=tournament, first_name="Mia", last_name="Schulz", login_email="old@example.test"
    )
    response = _login_upload(host_client, tournament, "Mia,Schulz,,")
    assert "would be unlinked" not in response.content.decode()
    _confirm(host_client, tournament, confirm_overwrite="on")
    mia.refresh_from_db()
    assert mia.login_email == ""
