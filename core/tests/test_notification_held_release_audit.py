"""Explicit early release records its actor; normal planning remains unaudited."""

import datetime as dt
import json
from types import SimpleNamespace

import pytest
from auditlog.models import LogEntry
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from core.models import NotificationOptIn, NotificationSettings, OutboundEmail, TeamFollow
from core.notifications.planner import plan_tournament
from core.tests.factories import FieldFactory
from core.tests.notification_held_helpers import hold_a_change
from core.tests.notification_held_helpers import world as world
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db
EMAIL = "h1@example.test"


def _held(world, monkeypatch, combined=False):
    clock = SimpleNamespace(now=world.now)
    monkeypatch.setattr(timezone, "now", lambda: clock.now)
    if combined:
        conf = NotificationSettings.objects.get(tournament=world.tournament)
        conf.batch_minutes = 60
        conf.save(update_fields=["batch_minutes"])
        template = world.tournament.schedule_template
        template.rest_threshold_minutes = 0
        template.save(update_fields=["rest_threshold_minutes"])
        world.match.scheduled_start = world.now + dt.timedelta(minutes=45)
        world.match.save(update_fields=["scheduled_start"])
        plan_tournament(world.tournament, world.now - dt.timedelta(minutes=10))
        world.match.field = FieldFactory(tournament=world.tournament, name="Changed field")
        world.match.save(update_fields=["field"])
        plan_tournament(world.tournament, world.now - dt.timedelta(minutes=5))
        clock.now += dt.timedelta(minutes=30)
    else:
        hold_a_change(world)
    return clock


@pytest.mark.parametrize("role", ["host", "soccer.committee"])
@pytest.mark.parametrize("combined", [False, True])
def test_explicit_held_release_records_actor_on_actual_change_mail(
    world, monkeypatch, role, combined
):
    _held(world, monkeypatch, combined)
    actor = make_caller(role, world.tournament)
    world.client.force_login(actor)

    response = world.client.post(world.act, {"row": f"held-{EMAIL}", "do": "send_now"})

    assert response.status_code == 302
    delivery = OutboundEmail.objects.get(to_email=EMAIL, types__has_tag="change")
    assert delivery.types == (["reminder", "change"] if combined else ["change"])
    assert delivery.status == "queued"
    entry = LogEntry.objects.get_for_object(delivery).get()
    assert entry.actor_id == actor.pk and entry.actor_email == actor.email
    assert entry.changes["reason"][-1] == f"Sent now by {actor.email}"
    assert "send_after" in entry.changes


def test_a_pure_reminder_created_during_held_release_is_not_an_early_change_audit(
    world, monkeypatch
):
    _held(world, monkeypatch, combined=True)
    personal = NotificationOptIn.objects.get(tournament=world.tournament, email=EMAIL)
    personal.changes = False
    personal.save(update_fields=["changes"])

    response = world.client.post(world.act, {"row": f"held-{EMAIL}", "do": "send_now"})

    assert response.status_code == 302
    delivery = OutboundEmail.objects.get(to_email=EMAIL, kind="reminder")
    assert delivery.types == ["reminder"]
    assert not LogEntry.objects.get_for_object(delivery).exists()


def test_a_capped_release_without_created_mail_does_not_invent_an_action_audit(
    world, monkeypatch, settings
):
    _held(world, monkeypatch)
    settings.NOTIFY_CHANGES_PER_RECIPIENT_PER_HOUR = 0
    before = LogEntry.objects.filter(
        content_type__app_label="core", content_type__model="outboundemail"
    ).count()

    response = world.client.post(world.act, {"row": f"held-{EMAIL}", "do": "send_now"})

    assert response.status_code == 302
    assert not OutboundEmail.objects.filter(to_email=EMAIL).exists()
    assert (
        LogEntry.objects.filter(
            content_type__app_label="core", content_type__model="outboundemail"
        ).count()
        == before
    )


def test_ordinary_planner_release_stays_unaudited(world, monkeypatch):
    clock = _held(world, monkeypatch)
    clock.now += dt.timedelta(minutes=31)

    plan_tournament(world.tournament, clock.now, only_email=EMAIL)

    delivery = OutboundEmail.objects.get(to_email=EMAIL, kind="change")
    assert not LogEntry.objects.get_for_object(delivery).exists()


@pytest.mark.usefixtures("archive_deletes_data")
def test_a_visitors_explicit_held_release_keeps_the_archive_audit_redaction(world, monkeypatch):
    cache.clear()
    conf = NotificationSettings.objects.get(tournament=world.tournament)
    conf.public_follow_enabled = True
    conf.save(update_fields=["public_follow_enabled"])
    email = "visitor@example.test"
    follow_url = reverse(
        "tournament:team_follow",
        kwargs={
            "slug": world.tournament.slug,
            "abbrev": world.league.abbrev,
            "team_pk": world.home.pk,
        },
    )
    assert world.client.post(follow_url, {"email": email}).status_code == 302
    follow = TeamFollow.objects.get(email=email)
    assert world.client.post(reverse("core:notify_confirm", args=[follow.token])).status_code == 200
    _held(world, monkeypatch)

    assert (
        world.client.post(world.act, {"row": f"held-{email}", "do": "send_now"}).status_code == 302
    )

    delivery = OutboundEmail.objects.get(to_email=email, kind="change")
    entry = LogEntry.objects.get_for_object(delivery).get()
    before = LogEntry.objects.values().get(pk=entry.pk)
    assert entry.actor_id == world.host.pk and email in entry.object_repr
    archive = reverse("tournament:archive", kwargs={"slug": world.tournament.slug})
    assert world.client.post(archive, {"archive": "1"}).status_code == 302
    after = LogEntry.objects.values().get(pk=entry.pk)
    assert email not in json.dumps(after, default=str)
    assert {
        key: value for key, value in before.items() if key not in ("object_repr", "changes")
    } == {key: value for key, value in after.items() if key not in ("object_repr", "changes")}
