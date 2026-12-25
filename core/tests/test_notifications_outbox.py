"""The notification outbox (#184): claiming, limits, retries, archive, tracking, headers."""

import datetime
import smtplib
from zoneinfo import ZoneInfo

import pytest
from django.core import mail
from django.core.mail import EmailMultiAlternatives
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import (
    NotificationOptIn,
    NotificationSettings,
    NotifierStatus,
    OutboundEmail,
    Team,
    TeamFollow,
)
from core.notifications import outbox
from core.notifications.passes import PLANNERS, register_planner, run_pass
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory

pytestmark = pytest.mark.django_db

BASE = "https://scoreboard.example.test"


@pytest.fixture(autouse=True)
def _base_url():
    with override_settings(PUBLIC_BASE_URL=BASE):
        yield


@pytest.fixture
def tourney():
    t = TournamentFactory()
    NotificationSettings.objects.create(tournament=t, enabled=True)
    return t


def says(line, scope=None) -> dict:
    """The payload of a reminder with one line."""
    return {"parts": [{"type": "reminder", "scope": scope, "line": line}]}


def queue(tournament, email="a@example.test", consent=True, **kwargs):
    defaults = {
        "kind": OutboundEmail.Kind.REMINDER,
        "send_after": timezone.now(),
        "subject": "Match at 10:00",
        "payload": {"heading": "Match at 10:00", "link_path": "/t/x/", **says("Table 3")},
    }
    merged = {**defaults, **kwargs}
    if merged["kind"] != OutboundEmail.Kind.FOLLOW_CONFIRM and consent:
        NotificationOptIn.objects.get_or_create(
            tournament=tournament, email=email, defaults={"source": "self"}
        )
        if merged["kind"] in OutboundEmail.NOTIFICATION_KINDS:
            team = Team.objects.filter(league__tournament=tournament).first()
            if team is None:
                team = TeamFactory(league=LeagueFactory(tournament=tournament))
            team.contacts.get_or_create(email=email, defaults={"kind": "mentor"})
    return OutboundEmail.objects.create(tournament=tournament, to_email=email, **merged)


def reset():
    """Start the next facet of a scenario from an empty outbox."""
    OutboundEmail.objects.all().delete()
    mail.outbox.clear()


def test_a_due_row_is_sent_logged_tracked_opened_and_never_sent_twice(tourney, client):
    optin = NotificationOptIn.objects.create(
        tournament=tourney, email="a@example.test", source="self"
    )
    manage_path = reverse("core:notify_manage", args=[optin.manage_token])
    delivery = queue(
        tourney,
        payload={
            "heading": "Match at 10:00",
            **says("Table 3"),
            "link_path": "/t/x/teams/1/",
            "manage_path": manage_path,
        },
    )
    result = outbox.drain()
    assert result.sent == 1
    delivery.refresh_from_db()
    assert delivery.status == "sent" and delivery.sent_at and delivery.attempts == 1
    sent = delivery
    assert sent.kind == OutboundEmail.Kind.REMINDER and sent.status == "sent"
    message = mail.outbox[0]
    assert message.to == ["a@example.test"]
    assert message.extra_headers["List-Unsubscribe"] == f"<{BASE}{manage_path}>"
    assert message.extra_headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    # Tracked (decided 2026-10-29) and disclosed in the body.
    assert reverse("core:mail_open", args=[sent.tracking_token]) in message.alternatives[0][0]
    (link_key,) = sent.click_map
    assert f"{BASE}/mail/click/{sent.tracking_token}/{link_key}/" in message.body
    assert "whether it was opened" in message.body
    assert sent.click_map[link_key] == f"{BASE}/t/x/teams/1/"

    client.get(reverse("core:mail_open", args=[delivery.tracking_token]))
    delivery.refresh_from_db()
    assert delivery.status == "opened" and delivery.sent_at, "opening shows on the delivery"
    assert outbox.drain().sent == 0 and len(mail.outbox) == 1, "a second drain does not resend"

    waiting = queue(tourney, email="b@example.test")
    with override_settings(NOTIFY_SEND_PER_MINUTE=1):
        assert outbox.drain().sent == 0, "a sent, opened mail still counts against the limits"
    waiting.send_after = timezone.now() + datetime.timedelta(minutes=5)
    waiting.save(update_fields=["send_after"])
    assert outbox.drain().sent == 0 and len(mail.outbox) == 1, "a row not yet due waits"


def test_rows_are_sent_or_dropped_by_what_is_true_at_send_time(tourney):
    archived = TournamentFactory()
    NotificationSettings.objects.create(tournament=archived, enabled=True)
    off = TournamentFactory()
    NotificationSettings.objects.create(tournament=off, enabled=False)
    conf = NotificationSettings.objects.get(tournament=tourney)
    conf.public_follow_enabled = True
    conf.save()
    past = (timezone.now() - datetime.timedelta(minutes=1)).isoformat()
    in_archived = queue(archived, email="arch@example.test")
    archived.is_archived = True
    archived.save(update_fields=["is_archived"])
    switched_off = queue(off, email="off@example.test")
    expired = queue(
        tourney,
        email="late@example.test",
        payload={"heading": "x", "expires_at": past},
    )
    opted_out = queue(tourney, email="out@example.test")
    row = NotificationOptIn.objects.get(email="out@example.test")
    row.opted_out_at = timezone.now()  # V2-4: queued before the opt-out
    row.save()
    team = TeamFactory(league=LeagueFactory(tournament=tourney))
    follow = TeamFollow.objects.create(
        tournament=tourney, team=team, email="f@example.test", confirmed_at=timezone.now()
    )
    follower = queue(
        tourney,
        email="f@example.test",
        consent=False,
        payload={"heading": "Reminder", **says("Table 3", ["team", team.pk])},
    )
    queue(
        tourney,
        email="html@example.test",
        payload={"heading": "<b>x</b>", **says("<script>alert(1)</script>")},
    )
    # Reviewers never opted in: the schedule switches (off here) do not apply to their digest.
    digest = OutboundEmail.objects.create(
        tournament=off,
        to_email="r@example.test",
        kind=OutboundEmail.Kind.REVIEW_DIGEST,
        subject="Changed documents to review",
        send_after=timezone.now(),
        payload={
            "heading": "Newer versions handed in on Sat 14 Mar",
            "lines": ["Alpha <b>· TDP · 14:05"],
            "link_path": "/t/x/documents/my-reviews/",
            "link_label": "Open My reviews",
            "why": "you review documents in this tournament",
        },
    )
    assert OutboundEmail.Kind.REVIEW_DIGEST in OutboundEmail.NOTIFICATION_KINDS
    composed = OutboundEmail.objects.create(
        tournament=off,
        to_email="c@example.test",
        subject="composed",
        html_body="<p>x</p>",
        plain_body="x",
        send_after=timezone.now(),
    )
    done = OutboundEmail.objects.create(
        tournament=off,
        to_email="done@example.test",
        subject="composed",
        status=OutboundEmail.Status.SENT,
        send_after=timezone.now(),
    )

    result = outbox.drain()

    assert (result.sent, result.dropped) == (4, 4)
    for delivery in (in_archived, switched_off, expired, opted_out):
        delivery.refresh_from_db()
        assert delivery.status == "dropped" and delivery.sent_at is None, delivery.to_email
    assert "archived" in in_archived.reason
    assert "off" in switched_off.reason
    assert "Too late" in expired.reason
    by_to = {m.to[0]: m for m in mail.outbox}
    assert set(by_to) == {
        "f@example.test",
        "html@example.test",
        "r@example.test",
        "c@example.test",
    }, "a confirmed follower without an opt-in is still sent"
    html = by_to["html@example.test"].alternatives[0][0]
    assert "<script>" not in html and "&lt;script&gt;" in html, "payload text is escaped"
    follower.refresh_from_db()
    assert follower.status == "sent"

    digest.refresh_from_db()
    assert digest.status == "sent" and digest.subject == "Changed documents to review"
    message = by_to["r@example.test"]
    assert "Newer versions handed in on Sat 14 Mar" in message.body
    assert (
        "Open My reviews:" in message.body
        and "you review documents in this tournament" in message.body
    )
    assert "Open the schedule" not in message.body and "stop these emails" not in message.body
    html = message.alternatives[0][0]
    assert "Alpha &lt;b&gt;· TDP · 14:05" in html and "<b>" not in html
    (link_key,) = digest.click_map
    assert digest.click_map[link_key] == f"{BASE}/t/x/documents/my-reviews/"
    assert by_to["c@example.test"].subject == "composed"
    assert by_to["c@example.test"].alternatives[0][0] == "<p>x</p>"  # the finished body, as is
    composed.refresh_from_db()
    assert composed.status == "sent"
    done.refresh_from_db()
    assert done.sent_at is None, "a composed row that was already sent is left alone"

    follow.unsubscribed_at = timezone.now()
    follow.save()
    again = queue(tourney, email="f@example.test", consent=False)
    outbox.drain()
    again.refresh_from_db()
    assert again.status == "dropped"


def test_failed_stale_and_unconfigured_rows_are_retried_marked_or_ended(tourney, monkeypatch):
    def boom(self, *a, **k):
        raise smtplib.SMTPException("down")

    tourney.timezone = "Asia/Tokyo"
    tourney.save(update_fields=["timezone"])
    delivery = queue(tourney)
    now = timezone.now()
    with monkeypatch.context() as patch:
        patch.setattr(EmailMultiAlternatives, "send", boom)
        for attempt, wait in enumerate((2, 10, 30), start=1):
            result = outbox.drain(now)
            delivery.refresh_from_db()
            assert result.retried == 1 and delivery.status == "queued"
            assert delivery.attempts == attempt
            assert delivery.send_after == now + datetime.timedelta(minutes=wait)
            local = delivery.send_after.astimezone(ZoneInfo("Asia/Tokyo"))
            assert f"trying again at {local:%a %-d %b %H:%M} JST." in delivery.reason
            now = delivery.send_after
        result = outbox.drain(now)
    delivery.refresh_from_db()
    assert result.failed == 1 and delivery.status == "error" and delivery.attempts == 4
    assert OutboundEmail.objects.filter(kind="reminder").count() == 1  # one row, reused
    reset()

    def render_boom(*a, **k):
        raise RuntimeError("render broke")

    with monkeypatch.context() as patch:
        patch.setattr(outbox, "render_delivery", render_boom)
        delivery = queue(tourney, attempts=outbox.MAX_ATTEMPTS - 1)
        result = outbox.drain()
    delivery.refresh_from_db()
    # an unexpected error on the last attempt counts as failed, not retried
    assert delivery.status == "error" and result.failed == 1 and result.retried == 0
    reset()

    stale = queue(
        tourney,
        email="stale@example.test",
        status="sending",
        claimed_at=timezone.now() - datetime.timedelta(minutes=30),
    )
    fresh = queue(tourney, email="fresh@example.test", status="sending", claimed_at=timezone.now())
    spent = queue(  # V2-11: no endless resend every 10 minutes
        tourney,
        email="spent@example.test",
        status="sending",
        attempts=outbox.MAX_ATTEMPTS,
        claimed_at=timezone.now() - datetime.timedelta(minutes=30),
    )
    result = outbox.drain()
    for row, status in ((stale, "sent"), (fresh, "sending"), (spent, "error")):
        row.refresh_from_db()
        assert row.status == status, row.to_email
    assert result.sent == 1 and [m.to[0] for m in mail.outbox] == ["stale@example.test"]
    reset()

    delivery = queue(tourney)
    with override_settings(PUBLIC_BASE_URL=""):
        result = outbox.drain()
    delivery.refresh_from_db()
    assert result.blocked == "no PUBLIC_BASE_URL" and delivery.status == "queued"
    assert delivery.reason == "PUBLIC_BASE_URL is not set."  # marked, so the host sees why
    result = outbox.drain(dry_run=True)
    delivery.refresh_from_db()
    assert result.would_send == [delivery.pk]
    assert delivery.status == "queued" and delivery.attempts == 0 and not mail.outbox


@pytest.mark.sweep
def test_send_limits_the_hourly_fuse_and_test_mode(tourney):
    for i in range(5):
        queue(tourney, email=f"p{i}@example.test")
    assert outbox.drain(limit=2).sent == 2, "a drain with a limit claims at most that many"
    assert OutboundEmail.objects.filter(status="queued").count() == 3
    reset()

    for i in range(5):
        queue(tourney, email=f"p{i}@example.test")
    with override_settings(NOTIFY_SEND_PER_MINUTE=2):
        assert outbox.drain().sent == 2
        assert outbox.drain().sent == 0  # the window is rolling: still 2 in the last minute
    assert OutboundEmail.objects.filter(status="queued").count() == 3
    reset()

    with override_settings(NOTIFY_EMAILS_PER_HOUR=1):
        queue(tourney, email="r1@example.test")
        queue(tourney, email="r2@example.test")
        queue(tourney, email="w@example.test", kind=OutboundEmail.Kind.WELCOME)
        result = outbox.drain()
    assert result.blocked == "hourly fuse"
    assert sorted(m.to[0] for m in mail.outbox) == ["r1@example.test", "w@example.test"]
    assert OutboundEmail.objects.get(to_email="r2@example.test").status == "queued"
    reset()

    # V2-10: fused rows older than the welcome row used to fill the whole claim window.
    now = timezone.now()
    queue(tourney, email="sent@example.test", sent_at=now, status="sent")
    OutboundEmail.objects.bulk_create(
        OutboundEmail(
            tournament=tourney,
            to_email=f"r{i}@example.test",
            kind=OutboundEmail.Kind.REMINDER,
            subject="s",
            send_after=now - datetime.timedelta(hours=1),
        )
        for i in range(55)
    )
    queue(tourney, email="w@example.test", kind=OutboundEmail.Kind.WELCOME, send_after=now)
    later = now + datetime.timedelta(minutes=2)  # the minute window is clear, the hour is not
    with override_settings(NOTIFY_EMAILS_PER_HOUR=1, NOTIFY_SEND_PER_MINUTE=1):
        claimed, _blocked = outbox._claim(later, dry_run=True, planned=(), limit=None)
    assert [d.to_email for d in claimed] == ["w@example.test"]
    reset()

    with override_settings(MAIL_TEST_MODE=True):
        delivery = queue(tourney)
        result = outbox.drain()
        delivery.refresh_from_db()
        assert not mail.outbox  # no SMTP call
        assert result.sent == 1 and delivery.status == "sent"
        assert delivery.reason == "would have been sent (test mode)"
        assert delivery.sent_at is not None
    reset()

    from core.notifications.render import absolute_url

    with override_settings(MAIL_TEST_MODE=True, PUBLIC_BASE_URL=""):
        assert absolute_url("/t/x/") == "http://localhost:8000/t/x/"
        delivery = queue(tourney)
        result = outbox.drain()
        delivery.refresh_from_db()
        assert result.blocked == "" and delivery.status == "sent", "test mode needs no base URL"
    reset()

    with override_settings(MAIL_TEST_MODE=False):
        delivery = queue(tourney)
        outbox.drain()
        delivery.refresh_from_db()
        assert len(mail.outbox) == 1 and delivery.reason == ""


def test_the_command_and_the_pass_record_the_heartbeat_and_survive_a_broken_planner(tourney):
    queue(tourney)
    call_command("send_due_notifications", "--dry-run")
    assert not NotifierStatus.objects.exists() and not mail.outbox, "a dry run leaves no trace"
    with pytest.raises(SystemExit) as stale:
        call_command("send_due_notifications", "--check")
    assert stale.value.code == 1, "no recent pass: the check fails"
    call_command("generate_regular_notifications")  # the healthcheck covers both loops
    call_command("send_due_notifications")
    status = NotifierStatus.get()
    assert status.last_pass_at and status.sent_last_pass == 1
    assert len(mail.outbox) == 1
    call_command("send_due_notifications", "--check")

    queue(tourney, email="two@example.test")
    run_pass()
    run_pass()
    assert len(mail.outbox) == 2, "two passes in a row send once"

    def broken(tournament, now):
        raise RuntimeError("planner broke")

    register_planner("broken planner", broken)
    try:
        queue(tourney, email="three@example.test")
        result = run_pass()
    finally:
        del PLANNERS["broken planner"]
    assert result.error == f"broken planner failed for: {tourney.slug}"
    assert result.error == NotifierStatus.get().last_error
    assert len(mail.outbox) == 3, "the outbox still drains"
    # V2-13: a green heartbeat is not enough when planning is broken.
    with pytest.raises(SystemExit):
        call_command("send_due_notifications", "--check")
    run_pass()  # healthy pass: the check is green again
    call_command("send_due_notifications", "--check")

    with override_settings(NOTIFY_EMAILS_PER_HOUR=1):
        queue(tourney, email="r1@example.test")
        queue(tourney, email="r2@example.test")
        run_pass()
        assert "Stopped" in NotifierStatus.get().last_error
        call_command("send_due_notifications", "--check")
