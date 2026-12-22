"""The site switch for sending messages, and the Sending messages page with "Run now" (#184).

Off (the default), the outbox keeps queueing but ``send_due_notifications`` sends nothing; a
message leaves the server only when the switch is on and the server runs in production
(``MAIL_TEST_MODE`` off).
"""

from datetime import timedelta
from io import StringIO

import pytest
from auditlog.models import LogEntry
from django.contrib.messages import get_messages
from django.core import mail
from django.core.management import call_command
from django.db import connection
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from core.activity.audit import site_entries
from core.mail.models import TEST_MODE_REASON, Mailing
from core.models import NotifierStatus, OutboundEmail, SiteSettings
from core.notifications import outbox, sending_views
from core.sending_switch import sends_mail
from core.tests.factories import OutboundEmailFactory, TournamentFactory
from core.tests.test_mailing import scheduled
from tests.helpers import make_caller

pytestmark = [pytest.mark.django_db, pytest.mark.sending_switch]

BASE = "https://scoreboard.example.test"


@pytest.fixture(autouse=True)
def _base_url():
    with override_settings(PUBLIC_BASE_URL=BASE):
        yield


def test_while_sending_is_off_messages_wait_in_the_outbox_until_it_is_switched_on():
    queued = OutboundEmailFactory(send_after=timezone.now())
    err = StringIO()

    call_command("send_due_notifications", stdout=StringIO(), stderr=err)

    queued.refresh_from_db()
    assert queued.status == "queued" and not mail.outbox
    assert queued.reason == outbox.SENDING_OFF_REASON  # the Outgoing messages page shows why
    assert err.getvalue().count("sending is switched off") == 1  # Run now shows it once
    status = NotifierStatus.get()
    assert status.last_pass_at is not None  # the scheduler still reports that it runs
    assert not status.planning_failed(status.last_pass_at)

    SiteSettings(mail_sending_enabled=True).save()
    call_command("send_due_notifications", stdout=StringIO(), stderr=StringIO())

    queued.refresh_from_db()
    assert queued.status == "sent" and len(mail.outbox) == 1


@override_settings(NOTIFY_SEND_PER_MINUTE=1)
def test_once_sending_is_on_a_backlog_no_longer_says_it_is_switched_off():
    first, second = (OutboundEmailFactory(send_after=timezone.now()) for _ in range(2))
    call_command("send_due_notifications", stdout=StringIO(), stderr=StringIO())

    SiteSettings(mail_sending_enabled=True).save()
    call_command("send_due_notifications", stdout=StringIO(), stderr=StringIO())

    rows = OutboundEmail.objects.filter(pk__in=[first.pk, second.pk])
    assert sorted(rows.values_list("status", flat=True)) == ["queued", "sent"]
    assert not rows.filter(reason=outbox.SENDING_OFF_REASON).exists()


def test_a_mailing_that_fails_to_expand_is_reported_as_a_problem(monkeypatch):
    SiteSettings(mail_sending_enabled=True).save()
    mailing = scheduled(TournamentFactory(), send_at=timezone.now() - timedelta(minutes=1))

    def broken(mailing, now):
        raise RuntimeError("broken rule")

    monkeypatch.setattr(outbox, "_expand", broken)
    err = StringIO()
    call_command("send_due_notifications", stdout=StringIO(), stderr=err)

    # Run now on the Sending messages page shows stderr as a warning.
    assert f"Mailing(s) {mailing.pk} could not be expanded" in err.getvalue()
    mailing.refresh_from_db()
    assert mailing.status == Mailing.Status.SCHEDULED  # the next pass tries again


def test_while_sending_is_off_a_due_scheduled_mailing_stays_scheduled_and_can_be_held():
    mailing = scheduled(TournamentFactory(), send_at=timezone.now() - timedelta(minutes=1))

    call_command("send_due_notifications", stdout=StringIO(), stderr=StringIO())

    mailing.refresh_from_db()
    assert mailing.status == Mailing.Status.SCHEDULED
    assert not OutboundEmail.objects.exists()
    assert mailing.hold() is True


@pytest.mark.parametrize(
    ("test_mode", "leaves"),
    [(True, False), (False, True)],
    ids=["test mode", "production"],
)
def test_with_the_switch_on_a_message_leaves_the_server_only_in_production(test_mode, leaves):
    SiteSettings(mail_sending_enabled=True).save()
    queued = OutboundEmailFactory(send_after=timezone.now())

    with override_settings(MAIL_TEST_MODE=test_mode):
        outbox.drain()

    queued.refresh_from_db()
    assert bool(mail.outbox) is leaves
    assert queued.status == "sent"
    assert (queued.reason == TEST_MODE_REASON) is test_mode


def test_a_site_admin_switches_sending_in_django_admin_and_each_change_is_logged(
    admin_client, admin_user
):
    assert not sends_mail()

    admin_client.post(reverse("admin:core_sitesettings_add"), {"mail_sending_enabled": "on"})

    assert sends_mail()
    (entry,) = site_entries().filter(content_type__model="sitesettings")
    assert entry.actor == admin_user
    assert entry.changes_dict["mail_sending_enabled"][1] == "True"

    admin_client.post(reverse("admin:core_sitesettings_change", args=[entry.object_pk]), {})

    assert not sends_mail()
    latest = site_entries().filter(content_type__model="sitesettings").first()
    assert latest.action == LogEntry.Action.UPDATE
    assert latest.changes_dict["mail_sending_enabled"] == ["True", "False"]


def test_the_previous_release_still_saves_site_settings_without_the_switch_column():
    """While a deploy or a rollback runs, the previous release writes the row without the column
    0017 adds; sending must then stay off."""
    q = connection.ops.quote_name
    with connection.cursor() as cursor:
        cursor.execute(
            f"INSERT INTO {q(SiteSettings._meta.db_table)} ({q('id')}, {q('archive_deletes_data')}) "
            "VALUES (1, %s)",
            [True],
        )

    assert SiteSettings.objects.get().mail_sending_enabled is False
    assert not sends_mail()


def test_run_now_runs_both_commands_and_one_failing_does_not_stop_the_other(
    admin_client, monkeypatch
):
    ran = []

    def fake_call_command(name, *args, **kwargs):
        ran.append(name)
        if name == "generate_regular_notifications":
            raise RuntimeError("broken")
        kwargs["stdout"].write("sent=0")

    monkeypatch.setattr(sending_views, "call_command", fake_call_command)

    response = admin_client.post(reverse("core:mail_sending"))

    assert response.status_code == 302
    assert ran == ["generate_regular_notifications", "send_due_notifications"]
    shown = [str(m) for m in get_messages(response.wsgi_request)]
    assert shown[:2] == [
        "generate_regular_notifications failed; the server log has the error.",
        "send_due_notifications: sent=0",
    ]


def test_run_now_reports_a_pass_that_failed_without_raising_as_a_problem(admin_client, monkeypatch):
    def fake_call_command(name, *args, **kwargs):
        kwargs["stdout"].write("sent=0")
        if name == "send_due_notifications":
            kwargs["stderr"].write("planner: broken")

    monkeypatch.setattr(sending_views, "call_command", fake_call_command)

    response = admin_client.post(reverse("core:mail_sending"))

    shown = [(m.level_tag, str(m)) for m in get_messages(response.wsgi_request)]
    assert shown[:2] == [
        ("success", "generate_regular_notifications: sent=0"),
        ("warning", "send_due_notifications: sent=0. planner: broken"),
    ]


def test_run_now_sends_what_is_due_and_records_the_run(admin_client):
    SiteSettings(mail_sending_enabled=True).save()
    queued = OutboundEmailFactory(send_after=timezone.now())

    admin_client.post(reverse("core:mail_sending"))

    queued.refresh_from_db()
    assert queued.status == "sent"
    assert NotifierStatus.get().last_pass_at is not None


def test_run_now_says_it_hides_the_late_warning_and_when_the_scheduler_itself_ran(
    admin_client, client
):
    scheduler_ran = timezone.now() - timedelta(hours=2)
    NotifierStatus.objects.create(pk=1, last_pass_at=scheduler_ran, scheduler_pass_at=scheduler_ran)

    response = admin_client.post(reverse("core:mail_sending"))

    [notice] = [str(m) for m in get_messages(response.wsgi_request) if m.level_tag == "info"]
    assert "for 3 minutes" in notice  # NOTIFIER_STALE_SECONDS, as on the host's page
    status = NotifierStatus.get()
    assert status.last_pass_manual and status.scheduler_pass_at == scheduler_ran
    assert status.timed_work_at is None  # Run now's timed work is not the scheduler's

    page = admin_client.get(reverse("core:mail_sending")).content.decode()
    assert 'id="scheduler-late"' not in page

    tournament = TournamentFactory()
    client.force_login(make_caller("host", tournament))
    settings_page = client.get(
        reverse("tournament:notification_settings", kwargs={"slug": tournament.slug})
    ).content.decode()
    assert "The last pass was a manual Run now" in settings_page


def _healthy():
    now = timezone.now()
    NotifierStatus.objects.update_or_create(
        pk=1, defaults={"last_pass_at": now, "scheduler_pass_at": now, "timed_work_at": now}
    )


def test_a_clean_run_now_does_not_hide_a_failed_scheduler_pass():
    now = timezone.now()
    later = now + timedelta(seconds=30)
    status = NotifierStatus(
        scheduler_pass_at=now,
        timed_work_at=now,
        last_error="boom",
        last_error_at=now,
        last_pass_at=later,
        last_pass_manual=True,
    )
    assert status.health_problem(later) == "The last pass failed: boom"


@pytest.mark.parametrize(
    ("error_age", "current"),
    [(timedelta(0), "Stopped: sending is switched off"), (timedelta(minutes=1), "")],
    ids=["from the latest pass", "resolved by a later clean pass"],
)
def test_only_the_latest_pass_s_problem_is_current(error_age, current):
    now = timezone.now()
    status = NotifierStatus(
        last_pass_at=now,
        last_error="Stopped: sending is switched off",
        last_error_at=now - error_age,
    )
    assert status.current_problem() == current


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({}, ""),
        ({"scheduler_pass_at": None}, "send_due_notifications"),
        ({"timed_work_at": timedelta(minutes=16)}, "generate_regular_notifications"),
    ],
    ids=["both loops ran", "sending loop never ran", "timed-work loop stalled"],
)
def test_the_healthcheck_covers_both_loops_of_the_scheduler(change, problem):
    _healthy()
    for field, age in change.items():
        value = None if age is None else timezone.now() - age
        NotifierStatus.objects.filter(pk=1).update(**{field: value})
    err = StringIO()

    if problem:
        with pytest.raises(SystemExit):
            call_command("send_due_notifications", "--check", stdout=StringIO(), stderr=err)
        assert problem in err.getvalue()
    else:
        call_command("send_due_notifications", "--check", stdout=StringIO(), stderr=err)


@override_settings(PUBLIC_BASE_URL="", MAIL_TEST_MODE=False)
def test_the_healthcheck_fails_without_public_base_url_in_production():
    _healthy()
    err = StringIO()
    with pytest.raises(SystemExit):
        call_command("send_due_notifications", "--check", stdout=StringIO(), stderr=err)
    assert "PUBLIC_BASE_URL" in err.getvalue()


@pytest.mark.parametrize(
    ("age", "warned"),
    [(None, True), (timedelta(minutes=2), False), (timedelta(minutes=4), True)],
    ids=["never ran", "ran 2 minutes ago", "ran 4 minutes ago"],
)
def test_the_page_warns_when_the_scheduler_last_ran_longer_ago_than_the_stale_limit(
    admin_client, age, warned
):
    if age is not None:
        NotifierStatus.objects.create(pk=1, last_pass_at=timezone.now() - age)

    response = admin_client.get(reverse("core:mail_sending"))

    assert response.status_code == 200
    assert (b'id="scheduler-late"' in response.content) is warned
    assert OutboundEmail.objects.count() == 0
