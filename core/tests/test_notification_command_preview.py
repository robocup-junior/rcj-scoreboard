"""The CLI previews newly due notifications without writing a pass."""

import datetime as dt
import io
import re

import pytest
from django.core import mail
from django.core.management import call_command
from django.db import connection
from django.utils import timezone

from core.models import (
    Mailing,
    NotificationOptIn,
    NotificationSettings,
    NotifiedItemState,
    NotifierStatus,
    OutboundEmail,
)
from core.notifications import planner
from core.notifications.passes import PLANNERS, register_planner, run_pass
from core.tests.factories import TournamentFactory
from core.tests.notification_review_helpers import at
from core.tests.notification_review_helpers import schedule as schedule

pytestmark = pytest.mark.django_db


@pytest.fixture
def due(schedule, settings, monkeypatch):
    settings.PUBLIC_BASE_URL = "https://preview.example.test"
    NotificationSettings.objects.create(tournament=schedule.tournament, enabled=True)
    planner.plan_tournament(schedule.tournament, at(8))
    monkeypatch.setattr(timezone, "now", lambda: at(13, 55))
    return schedule


def _no_writes(execute, sql, params, many, context):
    assert not re.match(r"\s*(INSERT|UPDATE|DELETE|ALTER|CREATE|DROP|TRUNCATE)", sql, re.I), sql
    assert "nextval" not in sql.lower(), sql
    return execute(sql, params, many, context)


def preview():
    before = [
        list(model.objects.order_by("pk").values())
        for model in (OutboundEmail, NotifiedItemState, NotifierStatus, Mailing)
    ]
    out, err = io.StringIO(), io.StringIO()
    with connection.execute_wrapper(_no_writes):
        call_command("send_due_notifications", "--dry-run", stdout=out, stderr=err)
    assert before == [
        list(model.objects.order_by("pk").values())
        for model in (OutboundEmail, NotifiedItemState, NotifierStatus, Mailing)
    ]
    assert not mail.outbox
    return out.getvalue(), err.getvalue()


@pytest.mark.parametrize(
    "status", [None, "queued", "sent", "dropped", "stale", "sending", "exhausted"]
)
def test_command_preview_counts_new_due_reminder_and_deduplicates_stored_keys(due, status):
    if status:
        row = planner.plan_tournament(due.tournament, at(13, 55), dry_run=True)[0].deliveries[0]
        row.status = "sending" if status in ("stale", "sending", "exhausted") else status
        row.claimed_at = at(13, 30) if status != "sending" else at(13, 55)
        row.attempts = 4 if status == "exhausted" else 1
        row.sent_at = at(13) if status == "sent" else None
        row.reason = "Dropped by organizer" if status == "dropped" else ""
        row.save()
    expected = 1 if status in (None, "queued", "stale") else 0
    output, _ = preview()
    assert f"Would send {expected} notification(s)." in output
    if status is None:
        assert not OutboundEmail.objects.exists() and not NotifierStatus.objects.exists()
        assert run_pass(at(13, 55)).drain.sent == 1


@pytest.mark.parametrize(
    "control", ["minute", "hour", "base_url", "optout", "archive", "dates", "disabled"]
)
def test_command_preview_respects_normal_planning_and_delivery_limits(due, settings, control):
    if control == "minute":
        settings.NOTIFY_SEND_PER_MINUTE = 0
    elif control == "hour":
        settings.NOTIFY_EMAILS_PER_HOUR = 0
    elif control == "base_url":
        settings.PUBLIC_BASE_URL = ""
    elif control == "optout":
        optin = NotificationOptIn.objects.get(tournament=due.tournament)
        optin.opted_out_at = at(13)
        optin.save()
    elif control == "archive":
        due.tournament.is_archived = True
        due.tournament.save()
    elif control == "dates":
        due.tournament.start_date += dt.timedelta(days=10)
        due.tournament.end_date += dt.timedelta(days=10)
        due.tournament.save()
    else:
        conf = NotificationSettings.objects.get(tournament=due.tournament)
        conf.enabled = False
        conf.save()
    output, _ = preview()
    assert "Would send 0 notification(s)." in output


@pytest.mark.parametrize("cap", ["minute", "hour"])
def test_preview_shares_send_allowance_with_existing_queue(due, settings, cap):
    if cap == "minute":
        settings.NOTIFY_SEND_PER_MINUTE = 1
    else:
        settings.NOTIFY_EMAILS_PER_HOUR = 0
    row = OutboundEmail.objects.create(
        tournament=due.tournament,
        to_email="old@example.test",
        subject="composed",
        send_after=at(13, 54),
    )
    with connection.execute_wrapper(_no_writes):
        result = run_pass(at(13, 55), dry_run=True)
    assert result.drain.would_send == [row.pk]
    assert result.drain.would_send_new == 0


def test_preview_checks_current_consent_for_existing_queued_mail(due):
    planner.plan_tournament(due.tournament, at(13, 55))
    optin = NotificationOptIn.objects.get(tournament=due.tournament)
    optin.opted_out_at = at(13, 55)
    optin.save()
    output, _ = preview()
    assert "Would send 0 notification(s)." in output


def test_preview_reports_due_scheduled_mailings_as_not_forecast(due):
    Mailing.objects.create(
        tournament=due.tournament, subject="Scheduled", send_at=at(13), status="scheduled"
    )
    output, error = preview()
    assert "Would send 1 notification(s)." in output
    assert "1 due scheduled mailing(s) not forecast" in error


def test_preview_keeps_healthy_tournaments_when_one_planner_fails(due, monkeypatch):
    broken = TournamentFactory(
        start_date=due.tournament.start_date, end_date=due.tournament.end_date
    )
    NotificationSettings.objects.create(tournament=broken, enabled=True)
    original = planner.plan_tournament

    def fail_one(tournament, *args, **kwargs):
        if tournament.pk == broken.pk:
            raise RuntimeError("broken schedule")
        return original(tournament, *args, **kwargs)

    monkeypatch.setattr(planner, "plan_tournament", fail_one)
    output, error = preview()
    assert "Would send 1 notification(s)." in output and "planning failed for:" in error


@pytest.fixture
def extra_planner(due):
    """A second registered planner that queues one digest-like mail of its own."""

    def row():
        return OutboundEmail(
            tournament=due.tournament,
            to_email="reviewer@example.test",
            subject="Digest",
            send_after=at(13, 55),
            dedupe_key="extra:1",
        )

    def plan_extra(now):
        row().save()

    def preview_extra(now):
        return [row()], ""

    register_planner(plan_extra, preview=preview_extra)
    yield plan_extra
    PLANNERS[:] = [p for p in PLANNERS if p.plan is not plan_extra]


def test_preview_forecasts_every_registered_planner_not_just_the_built_in_one(extra_planner):
    output, _ = preview()
    assert "Would send 2 notification(s)." in output
    result = run_pass(at(13, 55))
    assert result.drain.sent == 2


def test_a_failing_preview_is_reported_and_the_other_planners_still_count(due):
    def plan_broken(now):
        return 0

    def preview_broken(now):
        raise RuntimeError("preview broke")

    register_planner(plan_broken, preview=preview_broken)
    try:
        output, error = preview()
    finally:
        PLANNERS[:] = [p for p in PLANNERS if p.plan is not plan_broken]
    assert "Would send 1 notification(s)." in output
    assert "plan_broken: preview broke" in error


def test_every_planner_needs_a_preview():
    with pytest.raises(TypeError):
        register_planner(lambda now: 0)
