"""The publish pop-up (P-P1: MAIL-C a): the urgent list and the three notice buttons."""

import datetime as dt
import json
import zoneinfo

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import NotificationSettings, OutboundEmail
from core.notifications.planner import plan_tournament
from core.publish import notice as publish_notice
from soccer.publish import matches as publishing
from soccer.publish.snapshot import CHANGED
from soccer.tests import publish_changes_helpers as _base
from tests.calendar_tokens import with_tokens

world = _base.world  # the fixture of the publish tests
publish, resave = _base.publish, _base.resave

pytestmark = pytest.mark.django_db


def url(w, name):
    return reverse(f"tournament:{name}", kwargs={"slug": w.t.slug})


def post(client, u, payload):
    return client.post(
        u, json.dumps(with_tokens(payload, client, u)), content_type="application/json"
    )


def _soon_changed(w, minutes):
    """A published match whose working start is ``minutes`` from now (a moved match)."""
    m = w.match(1, home_team=w.mine, away_team=w.rival)
    publish(w, m)
    resave(m, scheduled_start=timezone.now() + dt.timedelta(minutes=minutes))
    return m


def _baseline(w):
    plan_tournament(w.t, timezone.now())  # everyone is up to date with the published state


def test_the_preview_lists_a_change_starting_within_the_warning_time_as_urgent(host_client, world):
    m = _soon_changed(world, 15)
    far = world.match(2, home_team=world.mine, away_team=world.third)
    publish(world, far)
    resave(far, scheduled_start=timezone.now() + dt.timedelta(hours=5))
    r = host_client.get(url(world, "calendar_publish_preview"), {"matches": f"{m.pk},{far.pk}"})
    j = r.json()
    assert r.status_code == 200 and j["warning_minutes"] == 30
    by_id = {i["id"]: i for i in j["items"]}
    kickoff = m.scheduled_start.astimezone(zoneinfo.ZoneInfo(world.t.timezone))
    assert by_id[m.pk]["urgent"] and by_id[m.pk]["what"] == f"was moved to {kickoff:%a %H:%M %Z}"
    assert not by_id[far.pk]["urgent"]


def test_the_preview_skips_what_is_published_and_unchanged(host_client, world):
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    publish(world, m)
    r = host_client.get(url(world, "calendar_publish_preview"), {"matches": str(m.pk)})
    assert r.json()["items"] == []


def test_wait_for_batching_queues_nothing_yet(host_client, world):
    m = _soon_changed(world, 300)
    _baseline(world)
    before = OutboundEmail.objects.filter(kind="change").count()
    r = post(host_client, url(world, "calendar_publish"), {"verb": "publish", "matches": [m.pk]})
    assert r.status_code == 200 and r.json()["ok"]
    assert OutboundEmail.objects.filter(kind="change").count() == before


def test_send_now_releases_the_change_notice_at_once(host_client, world):
    m = _soon_changed(world, 300)
    # published once, then moved: publish the move now
    _baseline(world)
    r = post(
        host_client,
        url(world, "calendar_publish"),
        {"verb": "publish", "matches": [m.pk], "notice": "now"},
    )
    assert r.status_code == 200, r.content
    assert OutboundEmail.objects.filter(kind="change", to_email="mum@example.test").exists()


def test_dont_notify_publishes_and_never_mails_it(host_client, world):
    m = _soon_changed(world, 300)
    _baseline(world)
    r = post(
        host_client,
        url(world, "calendar_publish"),
        {"verb": "publish", "matches": [m.pk], "notice": "none"},
    )
    assert r.status_code == 200, r.content
    m.refresh_from_db()
    assert m.publish_state != CHANGED
    later = timezone.now() + dt.timedelta(
        minutes=NotificationSettings.objects.get().batch_minutes + 5
    )
    plan_tournament(world.t, later)
    assert not OutboundEmail.objects.filter(kind="change").exists()


def test_an_unknown_notice_is_refused(host_client, world):
    m = _soon_changed(world, 300)
    r = post(
        host_client,
        url(world, "calendar_publish"),
        {"verb": "publish", "matches": [m.pk], "notice": "x"},
    )
    assert r.status_code == 400
    assert publish_notice.NOTICES == ("batch", "now", "none") and publishing.PUBLISH
