"""Queued mail uses the current recipient's privacy and unsubscribe authority."""

import re
from urllib.parse import urlsplit

import pytest
from django.core import mail
from django.urls import reverse

from core.models import NotificationOptIn, OutboundEmail
from core.notifications import optin as optins
from core.notifications import outbox
from core.notifications.audience import FollowerPrefs, audience
from core.notifications.planner import plan_tournament
from core.tests.factories import FieldFactory, StageFactory, TeamFactory
from core.tests.notification_follow_helpers import _clean as _clean
from core.tests.notification_follow_helpers import at, confirm
from core.tests.notification_follow_helpers import world as world
from soccer.tests.factories import MatchFactory, RefereeFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db
EMAIL = "v@example.test"


def _queued(world, client, ordinary=""):
    subscription = confirm(client, world, world.team)
    assert outbox.drain(at(8)).sent == 1
    mail.outbox.clear()
    personal = None
    if ordinary:
        if ordinary == "contact":
            world.team.contacts.create(email=EMAIL, kind="mentor")
        else:
            RefereeFactory(
                tournament=world.tournament, person__email=EMAIL, person__user=None, active=True
            )
        personal = optins.record_optin(world.tournament, EMAIL, source="self")[0]
    MatchFactory(
        stage=StageFactory(league=world.league, status="open"),
        home_team=world.team,
        away_team=TeamFactory(league=world.league),
        field=FieldFactory(tournament=world.tournament),
        scheduled_start=at(14),
    )
    plan_tournament(world.tournament, at(8))
    plan_tournament(world.tournament, at(13, 50))
    reminder = OutboundEmail.objects.get(kind="reminder")
    return subscription, personal, reminder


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


# The role and the opt-out change the fallback together (a referee flag is dropped on opt-out);
# the footer or header link is varied once, on the opted-out follow link.
@pytest.mark.parametrize(
    ("ordinary", "optout", "surface"),
    [
        ("contact", False, "footer"),
        ("contact", True, "footer"),
        ("referee", False, "footer"),
        ("referee", True, "footer"),
        ("contact", True, "header"),
    ],
)
def test_waiting_ordinary_mail_becomes_private_if_it_falls_back_to_a_follow(
    client, world, ordinary, optout, surface
):
    subscription, personal, reminder = _queued(world, client, ordinary)
    assert reminder.for_referee is (ordinary == "referee")
    if optout:
        assert (
            client.post(
                reverse("core:notify_manage", args=[personal.manage_token]), {"action": "optout"}
            ).status_code
            == 200
        )
    recipient = audience(world.tournament)[EMAIL]
    assert isinstance(recipient.optin, FollowerPrefs) is optout

    assert outbox.drain(at(13, 51)).sent == 1

    reminder.refresh_from_db()
    client.force_login(make_caller("soccer.committee", world.tournament))
    response = client.get(
        reverse("tournament:mail_detail", kwargs={"slug": world.tournament.slug, "pk": reminder.pk})
    )
    assert response.status_code == (404 if optout else 200)
    if optout:
        assert subscription.token.encode() not in response.content
        assert reminder.payload["recipient_sports"] == {} and not reminder.for_referee
        expected = reverse("core:notify_follow", args=[subscription.token])
    else:
        assert subscription.token not in reminder.plain_body
        expected = reverse("core:notify_manage", args=[personal.manage_token])
    _unsubscribe(client, mail.outbox[0], surface, expected)
    personal.refresh_from_db()
    subscription.refresh_from_db()
    assert not personal.active
    assert subscription.active is not optout


@pytest.mark.parametrize("gain_optin", [False, True])
@pytest.mark.parametrize("surface", ["footer", "header"])
def test_waiting_follower_mail_uses_new_personal_unsubscribe_authority(
    client, world, gain_optin, surface
):
    subscription, _, reminder = _queued(world, client)
    assert reminder.payload["recipient_sports"] == {} and not reminder.for_referee
    personal = None
    if gain_optin:
        assert (
            client.post(reverse("core:notify_follow", args=[subscription.token])).status_code == 200
        )
        world.team.contacts.create(email=EMAIL, kind="mentor")
        personal = optins.record_optin(world.tournament, EMAIL, source="self")[0]
        assert NotificationOptIn.objects.count() == 1
        assert OutboundEmail.objects.filter(pk=reminder.pk, status="queued").exists()

    assert outbox.drain(at(13, 51)).sent == 1

    reminder.refresh_from_db()
    expected = reverse(
        "core:notify_manage" if gain_optin else "core:notify_follow",
        args=[personal.manage_token if gain_optin else subscription.token],
    )
    if gain_optin:
        assert subscription.token not in reminder.plain_body
        assert not reminder.payload.get("follow_stops")
    assert reminder.payload["recipient_sports"] == {} and not reminder.for_referee
    _unsubscribe(client, mail.outbox[0], surface, expected)
    subscription.refresh_from_db()
    assert not subscription.active
    if gain_optin:
        personal.refresh_from_db()
        assert not personal.active


def test_personal_optout_does_not_rewrite_legitimate_sent_history(client, world):
    subscription, personal, reminder = _queued(world, client, "contact")
    assert outbox.drain(at(13, 51)).sent == 1
    before = OutboundEmail.objects.values().get(pk=reminder.pk)
    assert subscription.token not in before["plain_body"]
    assert (
        client.post(
            reverse("core:notify_manage", args=[personal.manage_token]), {"action": "optout"}
        ).status_code
        == 200
    )

    assert outbox.drain(at(13, 52)).sent == 0

    assert OutboundEmail.objects.values().get(pk=reminder.pk) == before
    client.force_login(make_caller("soccer.committee", world.tournament))
    response = client.get(
        reverse("tournament:mail_detail", kwargs={"slug": world.tournament.slug, "pk": reminder.pk})
    )
    assert response.status_code == 200 and subscription.token.encode() not in response.content
