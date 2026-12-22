"""Queued mail uses the current recipient's privacy and unsubscribe authority."""

import re
from urllib.parse import urlsplit

import pytest
from django.core import mail
from django.core.cache import cache
from django.urls import reverse

from core.models import OutboundEmail, TeamFollow
from core.notifications import optin as optins
from core.notifications import outbox
from core.notifications.audience import FollowerPrefs, audience
from core.notifications.planner import plan_tournament
from core.tests.factories import FieldFactory, StageFactory, TeamFactory
from core.tests.notification_follow_helpers import _clean as _clean
from core.tests.notification_follow_helpers import at, follow
from core.tests.notification_follow_helpers import world as world
from soccer.tests.factories import MatchFactory, RefereeFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


def _unsubscribe(client, message, surface, expected_path):
    if surface == "header":
        path = urlsplit(message.extra_headers["List-Unsubscribe"].strip("<>")).path
    else:
        links = re.findall(r'href="([^"]+)"', message.alternatives[0][0])
        paths = [
            urlsplit(link).path for link in links if urlsplit(link).path.startswith("/notify/")
        ]
        assert paths == [expected_path]
        path = paths[0]
    assert path == expected_path and expected_path in message.body
    assert client.post(path, {"List-Unsubscribe": "One-Click"}).status_code == 200


def _follow(client, world, email):
    cache.clear()
    assert follow(client, world, email).status_code == 302
    subscription = TeamFollow.objects.get(team=world.team, email=email)
    assert client.post(reverse("core:notify_confirm", args=[subscription.token])).status_code == 200
    return subscription


def test_waiting_mail_uses_the_recipients_current_privacy_and_unsubscribe_authority(client, world):
    """One planned world, ten recipients (slow: a follow and a queued reminder each).

    ``fallback``: ordinary mail that falls back to a follow when the person opts out;
    ``gain``: follower mail whose recipient became an ordinary contact while it waited."""
    fallback = {  # email -> (ordinary kind, personal opt-out, unsubscribe surface)
        "contact-in@example.test": ("contact", False, "footer"),
        "contact-out@example.test": ("contact", True, "footer"),
        "referee-in@example.test": ("referee", False, "footer"),
        "referee-out@example.test": ("referee", True, "footer"),
        "contact-out-header@example.test": ("contact", True, "header"),
    }
    gain = {  # email -> (becomes a contact, unsubscribe surface)
        "follower-footer@example.test": (False, "footer"),
        "follower-header@example.test": (False, "header"),
        "gained-footer@example.test": (True, "footer"),
        "gained-header@example.test": (True, "header"),
    }
    history = "history@example.test"
    subscriptions = {e: _follow(client, world, e) for e in (*fallback, *gain, history)}
    assert outbox.drain(at(8)).sent == len(subscriptions)
    mail.outbox.clear()
    personal = {}
    for email, (ordinary, _optout, _surface) in fallback.items():
        if ordinary == "contact":
            world.team.contacts.create(email=email, kind="mentor")
        else:
            RefereeFactory(
                tournament=world.tournament, person__email=email, person__user=None, active=True
            )
        personal[email] = optins.record_optin(world.tournament, email, source="self")[0]
    world.team.contacts.create(email=history, kind="mentor")
    personal[history] = optins.record_optin(world.tournament, history, source="self")[0]
    MatchFactory(
        stage=StageFactory(league=world.league, status="open"),
        home_team=world.team,
        away_team=TeamFactory(league=world.league),
        field=FieldFactory(tournament=world.tournament),
        scheduled_start=at(14),
    )
    plan_tournament(world.tournament, at(8))
    plan_tournament(world.tournament, at(13, 50))
    reminders = {e: OutboundEmail.objects.get(kind="reminder", to_email=e) for e in subscriptions}
    for email, (ordinary, optout, _surface) in fallback.items():
        assert reminders[email].for_referee is (ordinary == "referee"), email
        if optout:
            manage = reverse("core:notify_manage", args=[personal[email].manage_token])
            assert client.post(manage, {"action": "optout"}).status_code == 200
        recipient = audience(world.tournament)[email]
        assert isinstance(recipient.optin, FollowerPrefs) is optout, email
    for email, (becomes_contact, _surface) in gain.items():
        assert reminders[email].payload["recipient_sports"] == {}
        assert not reminders[email].for_referee
        if becomes_contact:
            stop = reverse("core:notify_follow", args=[subscriptions[email].token])
            assert client.post(stop).status_code == 200
            world.team.contacts.create(email=email, kind="mentor")
            personal[email] = optins.record_optin(world.tournament, email, source="self")[0]
            assert OutboundEmail.objects.filter(pk=reminders[email].pk, status="queued").exists()

    assert outbox.drain(at(13, 51)).sent == len(subscriptions)

    messages = {m.to[0]: m for m in mail.outbox}
    for email, (_ordinary, optout, surface) in fallback.items():
        reminder = reminders[email]
        reminder.refresh_from_db()
        client.force_login(make_caller("soccer.committee", world.tournament))
        detail = reverse(
            "tournament:mail_detail", kwargs={"slug": world.tournament.slug, "pk": reminder.pk}
        )
        response = client.get(detail)
        assert response.status_code == (404 if optout else 200), email
        if optout:
            assert subscriptions[email].token.encode() not in response.content, email
            assert reminder.payload["recipient_sports"] == {} and not reminder.for_referee
            expected = reverse("core:notify_follow", args=[subscriptions[email].token])
        else:
            assert subscriptions[email].token not in reminder.plain_body, email
            expected = reverse("core:notify_manage", args=[personal[email].manage_token])
        _unsubscribe(client, messages[email], surface, expected)
        personal[email].refresh_from_db()
        subscriptions[email].refresh_from_db()
        assert not personal[email].active, email
        assert subscriptions[email].active is not optout, email
    for email, (becomes_contact, surface) in gain.items():
        reminder = reminders[email]
        reminder.refresh_from_db()
        if becomes_contact:
            assert subscriptions[email].token not in reminder.plain_body, email
            assert not reminder.payload.get("follow_stops"), email
            expected = reverse("core:notify_manage", args=[personal[email].manage_token])
        else:
            expected = reverse("core:notify_follow", args=[subscriptions[email].token])
        assert reminder.payload["recipient_sports"] == {} and not reminder.for_referee, email
        _unsubscribe(client, messages[email], surface, expected)
        subscriptions[email].refresh_from_db()
        assert not subscriptions[email].active, email
        if becomes_contact:
            personal[email].refresh_from_db()
            assert not personal[email].active, email

    # A personal opt-out does not rewrite legitimate sent history.
    before = OutboundEmail.objects.values().get(pk=reminders[history].pk)
    assert subscriptions[history].token not in before["plain_body"]
    manage = reverse("core:notify_manage", args=[personal[history].manage_token])
    assert client.post(manage, {"action": "optout"}).status_code == 200
    assert outbox.drain(at(13, 52)).sent == 0
    assert OutboundEmail.objects.values().get(pk=reminders[history].pk) == before
    client.force_login(make_caller("soccer.committee", world.tournament))
    detail = reverse(
        "tournament:mail_detail",
        kwargs={"slug": world.tournament.slug, "pk": reminders[history].pk},
    )
    response = client.get(detail)
    assert response.status_code == 200
    assert subscriptions[history].token.encode() not in response.content
