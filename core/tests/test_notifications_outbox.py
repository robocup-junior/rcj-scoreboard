"""The notification outbox (#184): claiming, limits, retries, archive, tracking, headers."""

import datetime

import pytest
from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import NotificationOptIn, NotificationSettings, OutboundEmail, Team
from core.notifications import outbox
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


@override_settings(NOTIFY_EMAILS_PER_HOUR=1)
def test_hourly_fuse_stops_reminders_but_not_welcome_mail(tourney):
    queue(tourney, email="r1@example.test")
    queue(tourney, email="r2@example.test")
    queue(tourney, email="w@example.test", kind=OutboundEmail.Kind.WELCOME)
    result = outbox.drain()
    assert result.blocked == "hourly fuse"
    assert sorted(m.to[0] for m in mail.outbox) == ["r1@example.test", "w@example.test"]
    assert OutboundEmail.objects.get(to_email="r2@example.test").status == "queued"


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


# --- the command ----------------------------------------------------------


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
