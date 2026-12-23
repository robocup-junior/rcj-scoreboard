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


def test_command_preview_counts_new_due_reminder_and_deduplicates_stored_keys(due):
    row = planner.plan_tournament(due.tournament, at(13, 55), dry_run=True)[0].deliveries[0]
    output, _ = preview()
    assert "Would send 1 notification(s)." in output
    assert not OutboundEmail.objects.exists() and not NotifierStatus.objects.exists()
    for status, expected in (
        ("queued", 1),
        ("stale", 1),
        ("sending", 0),
        ("exhausted", 0),
        ("sent", 0),
        ("dropped", 0),
    ):
        row.status = "sending" if status in ("stale", "sending", "exhausted") else status
        row.claimed_at = at(13, 30) if status != "sending" else at(13, 55)
        row.attempts = 4 if status == "exhausted" else 1
        row.sent_at = at(13) if status == "sent" else None
        row.reason = "Dropped by organizer" if status == "dropped" else ""
        row.save()
        output, _ = preview()
        assert f"Would send {expected} notification(s)." in output, status
    OutboundEmail.objects.all().delete()
    assert run_pass(at(13, 55)).drain.sent == 1


def test_command_preview_respects_normal_planning_and_delivery_limits(due, settings):
    tournament = due.tournament
    conf = NotificationSettings.objects.get(tournament=tournament)
    optin = NotificationOptIn.objects.get(tournament=tournament)

    def blocked(control):
        output, _ = preview()
        assert "Would send 0 notification(s)." in output, control

    settings.NOTIFY_SEND_PER_MINUTE = 0
    blocked("minute")
    settings.NOTIFY_SEND_PER_MINUTE = 100
    settings.NOTIFY_EMAILS_PER_HOUR = 0
    blocked("hour")
    settings.NOTIFY_EMAILS_PER_HOUR = 100
    settings.PUBLIC_BASE_URL = ""
    blocked("base_url")
    settings.PUBLIC_BASE_URL = "https://preview.example.test"
    optin.opted_out_at = at(13)
    optin.save()
    blocked("optout")
    optin.opted_out_at = None
    optin.save()
    tournament.is_archived = True
    tournament.save()
    blocked("archive")
    tournament.is_archived = False
    tournament.save()
    tournament.start_date += dt.timedelta(days=10)
    tournament.end_date += dt.timedelta(days=10)
    tournament.save()
    blocked("dates")
    tournament.start_date -= dt.timedelta(days=10)
    tournament.end_date -= dt.timedelta(days=10)
    tournament.save()
    conf.enabled = False
    conf.save()
    blocked("disabled")
    conf.enabled = True
    conf.save()
    output, _ = preview()
    assert "Would send 1 notification(s)." in output, "with every switch back on it forecasts"

    # The forecast shares the send allowance with what is already queued.
    row = OutboundEmail.objects.create(
        tournament=tournament,
        to_email="old@example.test",
        subject="composed",
        send_after=at(13, 54),
    )
    for cap in ("NOTIFY_SEND_PER_MINUTE", "NOTIFY_EMAILS_PER_HOUR"):
        setattr(settings, cap, 1 if cap == "NOTIFY_SEND_PER_MINUTE" else 0)
        with connection.execute_wrapper(_no_writes):
            result = run_pass(at(13, 55), dry_run=True)
        assert result.drain.would_send == [row.pk], cap
        assert result.drain.would_send_new == 0, cap
        setattr(settings, cap, 100)


def test_preview_reports_every_planner_and_keeps_the_healthy_ones(due, monkeypatch):
    Mailing.objects.create(
        tournament=due.tournament, subject="Scheduled", send_at=at(13), status="scheduled"
    )
    output, error = preview()
    assert "Would send 1 notification(s)." in output
    assert "1 due scheduled mailing(s) not forecast" in error

    broken = TournamentFactory(
        start_date=due.tournament.start_date, end_date=due.tournament.end_date
    )
    NotificationSettings.objects.create(tournament=broken, enabled=True)
    original = planner.plan_tournament

    def fail_one(tournament, *args, **kwargs):
        if tournament.pk == broken.pk:
            raise RuntimeError("broken schedule")
        return original(tournament, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(planner, "plan_tournament", fail_one)
        output, error = preview()
    assert "Would send 1 notification(s)." in output and "planning failed for:" in error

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

    # The queue is checked against current consent.
    planner.plan_tournament(due.tournament, at(13, 55))
    optin = NotificationOptIn.objects.get(tournament=due.tournament)
    optin.opted_out_at = at(13, 55)
    optin.save()
    output, _ = preview()
    assert "Would send 0 notification(s)." in output
    optin.opted_out_at = None
    optin.save()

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

    register_planner(plan_extra, preview=lambda now: ([row()], ""))
    try:
        output, _ = preview()
        assert "Would send 2 notification(s)." in output, "every registered planner is forecast"
        assert run_pass(at(13, 55)).drain.sent == 2
    finally:
        PLANNERS[:] = [p for p in PLANNERS if p.plan is not plan_extra]
