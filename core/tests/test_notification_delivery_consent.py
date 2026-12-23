"""Queued schedule mail must use current consent and audience membership."""

import pytest
from django.core import mail
from django.core.cache import cache
from django.urls import reverse

from core.models import NotificationOptIn, OutboundEmail
from core.notifications import audience as audience_module
from core.notifications import outbox
from core.notifications.planner import plan_tournament
from core.tests.notification_consent_helpers import _at, _world

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _mail_settings(settings):
    cache.clear()
    settings.PUBLIC_BASE_URL = "https://scoreboard.example.test"


def _queue(world, kind="reminder"):
    plan_tournament(world.tournament, _at(8))
    if kind == "change":
        world.match.scheduled_start = _at(15)
        world.match.save(update_fields=["scheduled_start"])
        now = _at(9)
    else:
        now = _at(13, 30)
    plan_tournament(world.tournament, now)
    delivery = OutboundEmail.objects.get(
        tournament=world.tournament, to_email=world.email, kind=kind
    )
    assert delivery.types == [kind] and delivery.status == "queued"
    return delivery, now


def test_queued_type_obeys_preferences_changed_before_delivery(client, monkeypatch):
    """Each type switched off by the recipient and by the tournament (a fresh world each)."""
    for kind in ("reminder", "change"):
        for disabled_by in ("recipient", "tournament"):
            world = _world(monkeypatch)
            delivery, now = _queue(world, kind)
            if disabled_by == "recipient":
                remaining = "changes" if kind == "reminder" else "reminders"
                response = client.post(
                    reverse("core:notify_manage", args=[world.optin.manage_token]),
                    {remaining: "on"},
                )
                assert response.status_code == 200
                world.optin.refresh_from_db()
                assert world.optin.active and getattr(world.optin, remaining)
            else:
                field = "reminders_enabled" if kind == "reminder" else "changes_enabled"
                setattr(world.conf, field, False)
                world.conf.save(update_fields=[field])

            result = outbox.drain(now)

            delivery.refresh_from_db()
            assert result.dropped == 1 and delivery.status == "dropped", (kind, disabled_by)
            assert not mail.outbox


def test_queued_mail_requires_a_current_role(monkeypatch):
    for role, remove in (
        ("contact", False),
        ("contact", True),
        ("referee", False),
        ("referee", True),
        ("extra", False),
        ("extra", True),
    ):
        mail.outbox.clear()
        world = _world(monkeypatch, role)
        delivery, now = _queue(world)
        if remove:
            if role == "contact":
                world.member.delete()
            elif role == "referee":
                world.member.active = False
                world.member.save(update_fields=["active"])
            else:
                world.membership.clear()
        where = (role, remove)
        assert (world.email in audience_module.audience(world.tournament)) is not remove, where
        assert NotificationOptIn.objects.get(pk=world.optin.pk).active

        result = outbox.drain(now)

        delivery.refresh_from_db()
        assert delivery.status == ("dropped" if remove else "sent"), where
        assert result.dropped == int(remove) and result.sent == int(not remove), where
        assert [m.to for m in mail.outbox] == ([] if remove else [[world.email]]), where


def test_recreated_contact_keeps_consent_and_receives_queued_mail(monkeypatch):
    world = _world(monkeypatch)
    delivery, now = _queue(world)
    before = NotificationOptIn.objects.values().get(pk=world.optin.pk)
    world.member.delete()
    world.team.contacts.create(email=world.email.upper(), kind="mentor")
    assert world.email in audience_module.audience(world.tournament)

    result = outbox.drain(now)

    delivery.refresh_from_db()
    assert result.sent == 1 and delivery.status == "sent"
    assert mail.outbox[0].to == [world.email]
    assert NotificationOptIn.objects.values().get(pk=world.optin.pk) == before
