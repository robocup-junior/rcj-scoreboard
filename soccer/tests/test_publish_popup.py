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


def _changed(w, seq, minutes):
    """A published match whose working start is ``minutes`` from now (a moved match)."""
    m = w.match(seq, home_team=w.mine, away_team=w.rival)
    publish(w, m)
    resave(m, scheduled_start=timezone.now() + dt.timedelta(minutes=minutes))
    return m


def _baseline(w):
    plan_tournament(w.t, timezone.now())  # everyone is up to date with the published state


def test_the_preview_lists_urgent_changes_and_the_three_notice_buttons_do_what_they_say(
    host_client, world
):
    urgent, far = _changed(world, 1, 15), _changed(world, 2, 300)
    unchanged = world.match(3, home_team=world.mine, away_team=world.third)
    publish(world, unchanged)
    drop, now, unknown = _changed(world, 4, 300), _changed(world, 5, 300), _changed(world, 6, 300)
    r = host_client.get(
        url(world, "calendar_publish_preview"),
        {"matches": f"{urgent.pk},{far.pk},{unchanged.pk}"},
    )
    j = r.json()
    assert r.status_code == 200 and j["warning_minutes"] == 30
    by_id = {i["id"]: i for i in j["items"]}
    kickoff = urgent.scheduled_start.astimezone(zoneinfo.ZoneInfo(world.t.timezone))
    assert by_id[urgent.pk]["urgent"]
    assert by_id[urgent.pk]["what"] == f"was moved to {kickoff:%a %H:%M %Z}"
    assert not by_id[far.pk]["urgent"]
    assert unchanged.pk not in by_id  # published and unchanged: nothing to list

    publish_url = url(world, "calendar_publish")
    _baseline(world)
    # Don't notify publishes and never mails it.
    r = post(host_client, publish_url, {"verb": "publish", "matches": [drop.pk], "notice": "none"})
    assert r.status_code == 200, r.content
    drop.refresh_from_db()
    assert drop.publish_state != CHANGED
    later = timezone.now() + dt.timedelta(
        minutes=NotificationSettings.objects.get().batch_minutes + 5
    )
    plan_tournament(world.t, later)
    assert not OutboundEmail.objects.filter(kind="change").exists()
    # Waiting for batching queues nothing yet.
    r = post(host_client, publish_url, {"verb": "publish", "matches": [far.pk]})
    assert r.status_code == 200 and r.json()["ok"]
    assert not OutboundEmail.objects.filter(kind="change").exists()
    # Send now releases the change notice at once.
    r = post(host_client, publish_url, {"verb": "publish", "matches": [now.pk], "notice": "now"})
    assert r.status_code == 200, r.content
    assert OutboundEmail.objects.filter(kind="change", to_email="mum@example.test").exists()
    # An unknown notice is refused.
    r = post(host_client, publish_url, {"verb": "publish", "matches": [unknown.pk], "notice": "x"})
    assert r.status_code == 400
    assert publish_notice.NOTICES == ("batch", "now", "none") and publishing.PUBLISH
