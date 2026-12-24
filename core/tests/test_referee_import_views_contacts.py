"""Referee import views: the notify consent and login email columns."""

import pytest
from django.test import Client
from django.utils import timezone

from core.models import NotificationOptIn, OutboundEmail, Person
from core.people.service import give_role, permission_role
from core.tests.factories import LeagueFactory, UserFactory
from core.tests.referee_import_commit import _commit
from core.tests.referee_import_views_helpers import _confirm, _flash, _upload
from core.views import referee_import
from documents.models import Reviewer
from soccer.tests.factories import RefereeFactory
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db


def _consent_upload(host_client, tournament, *rows):
    return _upload(host_client, tournament, *rows, header="first_name,last_name,notify_consent")


def _login_upload(host_client, tournament, *rows):
    return _upload(
        host_client,
        tournament,
        *rows,
        header="first_name,last_name,login_email,notify_consent",
    )


def _referee(tournament, first, **person):
    return RefereeFactory(
        tournament=tournament, person__first_name=first, person__last_name="Schulz", **person
    )


def test_the_notify_consent_column_records_a_consent_only_where_it_can(host_client, tournament):
    _referee(tournament, "Mia", person__email="mia@example.test")
    _referee(tournament, "Ann")  # without a login email
    _referee(tournament, "Bea", person__email="bea@example.test")
    _referee(tournament, "Cy", person__email="cy@example.test")
    optin = NotificationOptIn.objects.create(
        tournament=tournament,
        email="cy@example.test",
        source="self",
        opted_out_at=timezone.now(),
    )
    # One file for every case: a yes records a consent, a yes without a login email warns and
    # records nothing, "no" changes nothing, and a yes never reactivates an opted-out address.
    response = _consent_upload(
        host_client,
        tournament,
        "Mia,Schulz,yes",
        "Ann,Schulz,yes",
        "New,Person,yes",
        "Bea,Schulz,no",
        "Cy,Schulz,yes",
    )
    html = response.content.decode()
    assert "schedule emails" in html and "opted out" in html
    assert html.count("has no sign-in email") == 2
    _commit(host_client, tournament, confirm_overwrite="on")
    row = NotificationOptIn.objects.get(email="mia@example.test")
    assert row.source == "host" and row.recorded_by is not None and row.active
    assert "notify_consent" in row.consent_note
    assert NotificationOptIn.objects.count() == 2  # Mia's and Cy's earlier one
    optin.refresh_from_db()
    assert not optin.active and optin.source == "self"
    assert not OutboundEmail.objects.filter(kind="welcome").exists()

    # Junk is an error.
    response = _consent_upload(host_client, tournament, "Tim,Roth,maybe")
    assert "Not a yes/no value" in response.content.decode()


def test_the_login_email_column_sets_validates_and_overwrites_the_email(host_client, tournament):
    account = UserFactory(email="mia@example.test")
    response = _login_upload(
        host_client,
        tournament,
        "Mia,Schulz,Mia@Example.test,yes",
        "Tim,Roth,tim@example.test,",
        "Eva,Berg,,",
    )
    assert response.status_code == 200 and "Not an email" not in response.content.decode()
    _commit(host_client, tournament)
    mia = Person.objects.get(first_name="Mia")
    assert mia.email == "mia@example.test" and mia.user == account
    tim = Person.objects.get(first_name="Tim")
    assert tim.email == "tim@example.test" and tim.user is None
    assert Person.objects.get(first_name="Eva").email == ""
    row = NotificationOptIn.objects.get()  # the consent of a new row applies
    assert row.email == "mia@example.test" and row.source == "host" and row.recorded_by

    # It is validated and unique.
    _referee(tournament, "Old", person__email="x@example.test")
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

    # An overwrite shows the change (blank clears: the unlink test; an absent column keeps: the
    # overwrite test of test_referee_import_views).
    response = _login_upload(host_client, tournament, "Tim,Roth,new@example.test,")
    assert "tim@example.test → new@example.test" in response.content.decode()
    _commit(host_client, tournament, confirm_overwrite="on")
    tim.refresh_from_db()
    assert tim.email == "new@example.test"


@pytest.mark.sweep
def test_an_aborted_import_mails_nobody_and_a_committed_one_mails_each_referee(
    host_client, tournament, monkeypatch
):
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
    assert not OutboundEmail.objects.exists()

    monkeypatch.undo()
    _login_upload(host_client, tournament, *rows)
    _commit(host_client, tournament)
    mailed = OutboundEmail.objects.order_by("to_email").values_list("to_email", flat=True)
    assert list(mailed) == ["mia@example.test", "tim@example.test"]


def _linked(tournament, first):
    account = UserFactory(email=f"{first.lower()}@example.test")
    referee = _referee(
        tournament, first, person__email=f"{first.lower()}@example.test", person__user=account
    )
    return referee, account


def test_a_blank_login_email_unlinks_the_account_only_with_the_tick_and_never_a_reviewer(
    host_client, tournament
):
    # Without the tick the linked account stays; a referee with no account needs no tick.
    ann, account = _linked(tournament, "Ann")
    bo = _referee(tournament, "Bo", person__email="old@example.test")
    response = _login_upload(host_client, tournament, "Ann,Schulz,,", "Bo,Schulz,,")
    html = response.content.decode()
    assert "1 linked account would be unlinked" in html
    assert "blank for <strong>Ann Schulz</strong>." in html
    _commit(host_client, tournament, confirm_overwrite="on")
    ann.person.refresh_from_db()
    assert ann.person.user == account and ann.person.email == "ann@example.test"
    bo.person.refresh_from_db()
    assert bo.person.email == ""
    # With it, it goes.
    _login_upload(host_client, tournament, "Ann,Schulz,,")
    _commit(host_client, tournament, confirm_overwrite="on", confirm_unlink="on")
    ann.person.refresh_from_db()
    assert ann.person.user is None and ann.person.email == ""

    # A committee cannot unlink someone holding a host's roles: the same gate as a changed e-mail.
    cy, cy_account = _linked(tournament, "Cy")
    give_role(cy.person, permission_role(tournament, "rescue.committee"))
    chair = UserFactory()
    give_permission(chair, tournament, "soccer.committee")
    client = Client()
    client.force_login(chair)
    _login_upload(client, tournament, "Cy,Schulz,,")
    response = _confirm(client, tournament, confirm_overwrite="on", confirm_unlink="on")
    [message] = _flash(response)
    assert "only an organizer can change their sign-in email" in message
    cy.person.refresh_from_db()
    assert cy.person.user == cy_account and cy.person.email == "cy@example.test"

    # I4 (Ruling AL): a cleared e-mail or one with no account yet would drop a reviewer's review
    # assignments; the import names the person and leaves it to the referee form.
    LeagueFactory(tournament=tournament, league_type="soccer", abbrev="SRV")
    dee, dee_account = _linked(tournament, "Dee")
    give_role(dee.person, permission_role(tournament, "soccer.reviewer"))
    for cell in ("", "fresh@example.test"):
        _login_upload(host_client, tournament, f"Dee,Schulz,{cell},")
        response = _confirm(host_client, tournament, confirm_overwrite="on", confirm_unlink="on")
        [message] = _flash(response)
        assert message == (
            "Import aborted: Dee Schulz reviews documents with their sign-in account, which this "
            "row would remove. Change their e-mail on the referee form instead. No rows were "
            "committed."
        ), cell
        dee.person.refresh_from_db()
        assert dee.person.user == dee_account and dee.person.email == "dee@example.test"
        assert Reviewer.objects.filter(user=dee_account).exists()
    # A row moving the reviewer to an existing account moves the reviewer rows.
    new = UserFactory(email="new@example.test")
    _login_upload(host_client, tournament, "Dee,Schulz,new@example.test,")
    _commit(host_client, tournament, confirm_overwrite="on")
    dee.person.refresh_from_db()
    assert dee.person.user == new
    assert not Reviewer.objects.filter(user=dee_account).exists()
    assert Reviewer.objects.filter(user=new).exists()
