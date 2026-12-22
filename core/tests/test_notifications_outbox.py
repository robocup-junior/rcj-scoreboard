"""The notification outbox (#184): claiming, limits, retries, archive, tracking, headers."""

import datetime
import smtplib

import pytest
from django.core import mail
from django.core.mail import EmailMultiAlternatives
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import NotificationOptIn, NotificationSettings, NotifierStatus, OutboundEmail, Team
from core.notifications import outbox
from core.notifications.passes import PLANNERS, Planner, run_pass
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


def queue(tournament, email="a@example.test", consent=True, **kwargs):
    defaults = {
        "kind": OutboundEmail.Kind.REMINDER,
        "send_after": timezone.now(),
        "subject": "Match at 10:00",
        "payload": {"heading": "Match at 10:00", "lines": ["Table 3"], "link_path": "/t/x/"},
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


def test_a_due_row_is_sent_logged_and_tracked(tourney):
    optin = NotificationOptIn.objects.create(
        tournament=tourney, email="a@example.test", source="self"
    )
    manage_path = reverse("core:notify_manage", args=[optin.manage_token])
    delivery = queue(
        tourney,
        payload={
            "heading": "Match at 10:00",
            "lines": ["Table 3"],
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


def test_opening_the_mail_shows_on_the_delivery(tourney, client):
    delivery = queue(tourney)
    outbox.drain()
    delivery.refresh_from_db()
    client.get(reverse("core:mail_open", args=[delivery.tracking_token]))
    delivery.refresh_from_db()
    assert delivery.status == "opened" and delivery.sent_at


def test_not_due_rows_wait(tourney):
    queue(tourney, send_after=timezone.now() + datetime.timedelta(minutes=5))
    assert outbox.drain().sent == 0 and not mail.outbox


def test_a_second_drain_does_not_resend(tourney):
    queue(tourney)
    outbox.drain()
    assert outbox.drain().sent == 0
    assert len(mail.outbox) == 1


def test_archived_tournament_is_dropped_at_send_time(tourney):
    delivery = queue(tourney)
    tourney.is_archived = True
    tourney.save(update_fields=["is_archived"])
    result = outbox.drain()
    delivery.refresh_from_db()
    assert result.dropped == 1 and delivery.status == "dropped"
    assert "archived" in delivery.reason and not mail.outbox


def test_switched_off_tournament_is_dropped(tourney):
    delivery = queue(tourney)
    conf = NotificationSettings.objects.get(tournament=tourney)
    conf.enabled = False
    conf.save()
    outbox.drain()
    delivery.refresh_from_db()
    assert delivery.status == "dropped" and "off" in delivery.reason


def test_expired_row_is_dropped_as_too_late(tourney):
    past = (timezone.now() - datetime.timedelta(minutes=1)).isoformat()
    delivery = queue(tourney, payload={"heading": "x", "lines": [], "expires_at": past})
    outbox.drain()
    delivery.refresh_from_db()
    assert delivery.status == "dropped" and "Too late" in delivery.reason


def test_a_drain_with_a_limit_claims_at_most_that_many_rows(tourney):
    for i in range(5):
        queue(tourney, email=f"p{i}@example.test")
    assert outbox.drain(limit=2).sent == 2
    assert OutboundEmail.objects.filter(status="queued").count() == 3


@override_settings(NOTIFY_SEND_PER_MINUTE=2)
def test_per_minute_limit_leaves_the_rest_queued(tourney):
    for i in range(5):
        queue(tourney, email=f"p{i}@example.test")
    assert outbox.drain().sent == 2
    assert outbox.drain().sent == 0  # the window is rolling: still 2 in the last minute
    assert OutboundEmail.objects.filter(status="queued").count() == 3


@override_settings(NOTIFY_EMAILS_PER_HOUR=1)
def test_hourly_fuse_stops_reminders_but_not_welcome_mail(tourney):
    queue(tourney, email="r1@example.test")
    queue(tourney, email="r2@example.test")
    queue(tourney, email="w@example.test", kind=OutboundEmail.Kind.WELCOME)
    result = outbox.drain()
    assert result.blocked == "hourly fuse"
    assert sorted(m.to[0] for m in mail.outbox) == ["r1@example.test", "w@example.test"]
    assert OutboundEmail.objects.get(to_email="r2@example.test").status == "queued"


def test_failures_retry_with_backoff_then_fail(tourney, monkeypatch):
    def boom(self, *a, **k):
        raise smtplib.SMTPException("down")

    monkeypatch.setattr(EmailMultiAlternatives, "send", boom)
    delivery = queue(tourney)
    now = timezone.now()
    for attempt, wait in enumerate((2, 10, 30), start=1):
        result = outbox.drain(now)
        delivery.refresh_from_db()
        assert result.retried == 1 and delivery.status == "queued" and delivery.attempts == attempt
        assert delivery.send_after == now + datetime.timedelta(minutes=wait)
        now = delivery.send_after
    result = outbox.drain(now)
    delivery.refresh_from_db()
    assert result.failed == 1 and delivery.status == "error" and delivery.attempts == 4
    assert OutboundEmail.objects.filter(kind="reminder").count() == 1  # one row, reused


def test_a_stale_claim_is_requeued_not_lost(tourney):
    delivery = queue(
        tourney, status="sending", claimed_at=timezone.now() - datetime.timedelta(minutes=30)
    )
    outbox.drain()
    delivery.refresh_from_db()
    assert delivery.status == "sent"


def test_a_fresh_claim_is_left_to_its_owner(tourney):
    delivery = queue(tourney, status="sending", claimed_at=timezone.now())
    outbox.drain()
    delivery.refresh_from_db()
    assert delivery.status == "sending" and not mail.outbox


@override_settings(PUBLIC_BASE_URL="")
def test_without_a_base_url_nothing_is_sent_and_rows_stay_queued(tourney):
    delivery = queue(tourney)
    result = outbox.drain()
    delivery.refresh_from_db()
    assert result.blocked == "no PUBLIC_BASE_URL" and delivery.status == "queued"
    assert delivery.reason == "PUBLIC_BASE_URL is not set."  # marked, so the host sees why


def test_dry_run_writes_and_sends_nothing(tourney):
    delivery = queue(tourney)
    result = outbox.drain(dry_run=True)
    delivery.refresh_from_db()
    assert result.would_send == [delivery.pk]
    assert delivery.status == "queued" and delivery.attempts == 0 and not mail.outbox


def test_payload_text_is_escaped_in_the_html(tourney):
    queue(tourney, payload={"heading": "<b>x</b>", "lines": ["<script>alert(1)</script>"]})
    outbox.drain()
    html = mail.outbox[0].alternatives[0][0]
    assert "<script>" not in html and "&lt;script&gt;" in html


def test_a_review_digest_is_rendered_from_its_payload_and_ignores_the_notification_switch(tourney):
    conf = NotificationSettings.objects.get(tournament=tourney)
    conf.enabled = False  # reviewers never opted in: the schedule switches do not apply
    conf.save()
    delivery = OutboundEmail.objects.create(
        tournament=tourney,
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

    assert outbox.drain().sent == 1

    delivery.refresh_from_db()
    assert delivery.status == "sent" and delivery.subject == "Changed documents to review"
    message = mail.outbox[0]
    assert message.to == ["r@example.test"]
    assert "Newer versions handed in on Sat 14 Mar" in message.body
    assert (
        "Open My reviews:" in message.body
        and "you review documents in this tournament" in message.body
    )
    assert "Open the schedule" not in message.body and "stop these emails" not in message.body
    html = message.alternatives[0][0]
    assert "Alpha &lt;b&gt;· TDP · 14:05" in html and "<b>" not in html
    (link_key,) = delivery.click_map
    assert delivery.click_map[link_key] == f"{BASE}/t/x/documents/my-reviews/"


def test_sent_opened_mail_still_counts_against_the_send_limits(tourney, client):
    first = queue(tourney)
    outbox.drain()
    client.get(reverse("core:mail_open", args=[first.tracking_token]))
    queue(tourney, email="b@example.test")
    with override_settings(NOTIFY_SEND_PER_MINUTE=1):
        assert outbox.drain().sent == 0


def test_a_queued_composed_row_is_sent_when_due_and_needs_no_notification_switch(tourney):
    conf = NotificationSettings.objects.get(tournament=tourney)
    conf.enabled = False
    conf.save()
    OutboundEmail.objects.create(
        tournament=tourney,
        to_email="c@example.test",
        subject="composed",
        html_body="<p>x</p>",
        plain_body="x",
        send_after=timezone.now(),
    )
    assert outbox.drain().sent == 1 and mail.outbox[0].subject == "composed"
    assert mail.outbox[0].alternatives[0][0] == "<p>x</p>"  # the finished body, not rendered again


def test_a_composed_row_that_was_already_sent_is_left_alone(tourney):
    OutboundEmail.objects.create(
        tournament=tourney,
        to_email="c@example.test",
        subject="composed",
        status=OutboundEmail.Status.SENT,
        send_after=timezone.now(),
    )
    assert outbox.drain().sent == 0 and not mail.outbox


# --- the command ----------------------------------------------------------


def test_command_sends_and_records_the_heartbeat(tourney):
    queue(tourney)
    call_command("send_due_notifications")
    status = NotifierStatus.get()
    assert status.last_pass_at and status.sent_last_pass == 1
    assert len(mail.outbox) == 1


def test_command_dry_run_leaves_no_trace(tourney):
    queue(tourney)
    call_command("send_due_notifications", "--dry-run")
    assert not NotifierStatus.objects.exists() and not mail.outbox


def test_check_fails_without_a_recent_pass_and_passes_after_one(tourney):
    with pytest.raises(SystemExit) as stale:
        call_command("send_due_notifications", "--check")
    assert stale.value.code == 1
    call_command("generate_regular_notifications")  # the healthcheck covers both loops
    call_command("send_due_notifications")
    call_command("send_due_notifications", "--check")


def test_a_failing_planner_is_recorded_and_the_outbox_still_drains(tourney):
    def planner(now):
        raise RuntimeError("planner broke")

    entry = Planner(planner, preview=lambda now: ([], ""))
    PLANNERS.append(entry)
    try:
        queue(tourney)
        result = run_pass()
    finally:
        PLANNERS.remove(entry)
    assert "planner broke" in result.error
    assert "planner broke" in NotifierStatus.get().last_error
    assert len(mail.outbox) == 1


def test_two_passes_in_a_row_send_once(tourney):
    queue(tourney)
    run_pass()
    run_pass()
    assert len(mail.outbox) == 1


def test_check_fails_while_the_last_pass_had_a_planner_error(tourney):
    """V2-13: a green heartbeat is not enough when planning is broken."""

    def planner(now):
        raise RuntimeError("planner broke")

    entry = Planner(planner, preview=lambda now: ([], ""))
    PLANNERS.append(entry)
    call_command("generate_regular_notifications")  # the healthcheck covers both loops
    try:
        run_pass()
    finally:
        PLANNERS.remove(entry)
    with pytest.raises(SystemExit):
        call_command("send_due_notifications", "--check")
    run_pass()  # healthy pass: the check is green again
    call_command("send_due_notifications", "--check")


@override_settings(NOTIFY_EMAILS_PER_HOUR=1)
def test_check_stays_green_when_only_the_hourly_fuse_stopped_the_pass(tourney):
    queue(tourney, email="r1@example.test")
    queue(tourney, email="r2@example.test")
    call_command("generate_regular_notifications")  # the healthcheck covers both loops
    run_pass()
    assert "Stopped" in NotifierStatus.get().last_error
    call_command("send_due_notifications", "--check")


@override_settings(NOTIFY_EMAILS_PER_HOUR=1, NOTIFY_SEND_PER_MINUTE=1)
def test_spent_fuse_does_not_starve_welcome_mail_behind_fused_rows(tourney):
    """V2-10: fused rows older than the welcome row used to fill the whole claim window."""
    now = timezone.now()
    queue(tourney, email="sent@example.test", sent_at=now, status="sent")
    for i in range(60):
        queue(tourney, email=f"r{i}@example.test", send_after=now - datetime.timedelta(hours=1))
    queue(tourney, email="w@example.test", kind=OutboundEmail.Kind.WELCOME, send_after=now)
    later = now + datetime.timedelta(minutes=2)  # the minute window is clear, the hour is not
    claimed, _blocked = outbox._claim(later, dry_run=True)
    assert [d.to_email for d in claimed] == ["w@example.test"]


def test_a_stale_claim_that_used_up_its_attempts_ends_as_error(tourney):
    """V2-11: no endless resend every 10 minutes."""
    delivery = queue(
        tourney,
        status="sending",
        attempts=outbox.MAX_ATTEMPTS,
        claimed_at=timezone.now() - datetime.timedelta(minutes=30),
    )
    result = outbox.drain()
    delivery.refresh_from_db()
    assert delivery.status == "error" and not mail.outbox and result.sent == 0


def test_an_unexpected_error_on_the_last_attempt_counts_as_failed_not_retried(tourney, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("render broke")

    monkeypatch.setattr(outbox, "render_delivery", boom)
    delivery = queue(tourney, attempts=outbox.MAX_ATTEMPTS - 1)
    result = outbox.drain()
    delivery.refresh_from_db()
    assert delivery.status == "error" and result.failed == 1 and result.retried == 0


def test_mail_queued_before_an_opt_out_is_dropped_at_send_time(tourney):
    """V2-4."""
    delivery = queue(tourney)
    row = NotificationOptIn.objects.get()
    row.opted_out_at = timezone.now()
    row.save()
    result = outbox.drain()
    delivery.refresh_from_db()
    assert delivery.status == "dropped" and result.dropped == 1 and not mail.outbox


def test_mail_to_a_confirmed_follower_without_an_opt_in_is_still_sent(tourney):
    from core.models import TeamFollow
    from core.tests.factories import LeagueFactory, TeamFactory

    conf = NotificationSettings.objects.get(tournament=tourney)
    conf.public_follow_enabled = True
    conf.save()
    team = TeamFactory(league=LeagueFactory(tournament=tourney))
    follow = TeamFollow.objects.create(
        tournament=tourney, team=team, email="f@example.test", confirmed_at=timezone.now()
    )
    delivery = queue(
        tourney,
        email="f@example.test",
        consent=False,
        payload={"heading": "Reminder", "lines": ["Table 3"], "scopes": [["team", team.pk]]},
    )
    outbox.drain()
    delivery.refresh_from_db()
    assert delivery.status == "sent"
    follow.unsubscribed_at = timezone.now()
    follow.save()
    again = queue(tourney, email="f@example.test", consent=False)
    outbox.drain()
    again.refresh_from_db()
    assert again.status == "dropped"


# --- test mode (P-N9) -------------------------------------------------------------------------


@override_settings(MAIL_TEST_MODE=True)
def test_in_test_mode_nothing_is_delivered_and_the_row_says_so(tourney):
    delivery = queue(tourney)
    result = outbox.drain()
    delivery.refresh_from_db()
    assert not mail.outbox  # no SMTP call
    assert result.sent == 1 and delivery.status == "sent"
    assert delivery.reason == "would have been sent (test mode)"
    assert delivery.sent_at is not None


@override_settings(MAIL_TEST_MODE=True, PUBLIC_BASE_URL="")
def test_in_test_mode_links_fall_back_to_localhost_and_nothing_waits(tourney):
    from core.notifications.render import absolute_url

    assert absolute_url("/t/x/") == "http://localhost:8000/t/x/"
    delivery = queue(tourney)
    result = outbox.drain()
    delivery.refresh_from_db()
    assert result.blocked == "" and delivery.status == "sent"


@override_settings(MAIL_TEST_MODE=False)
def test_in_production_the_mail_is_delivered_without_a_reason(tourney):
    delivery = queue(tourney)
    outbox.drain()
    delivery.refresh_from_db()
    assert len(mail.outbox) == 1 and delivery.reason == ""
