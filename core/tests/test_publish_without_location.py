"""PB-01 (REQ-PB-025): an item without a location is published after a warning, never refused."""

import pytest
from django.urls import reverse

from core.models import TeamEvent
from core.tests import test_team_events_notify as base
from tests.helpers import make_caller, publish_items

pytestmark = pytest.mark.django_db
world = base.world


@pytest.fixture
def host_client(client, world):
    client.force_login(make_caller("host", world.tournament))
    return client


def url(t, name):
    return reverse("tournament:" + name, kwargs={"slug": t.slug})


def item(world, name, *, kind="interview", placed=False):
    row = base.make(world, published=False)
    row.name, row.kind = name, kind
    row.save()
    if not placed:
        row.fields.clear()
    return row


def test_the_popup_publishes_an_item_without_a_location(host_client, world):
    row = item(world, "Opening")
    done = publish_items(host_client, world.tournament, [("event", row.pk)])
    assert done.status_code == 200 and "1 calendar item(s)" in done.json()["message"]
    assert TeamEvent.objects.get(pk=row.pk).publish_state == "published"


def test_the_preview_names_the_item_without_a_location(host_client, world):
    opening = item(world, "Opening")
    lunch = item(world, "Lunch", kind="lunch")  # venue-wide: no location expected
    placed = item(world, "Briefing", placed=True)
    keys = ",".join(f"event:{e.pk}" for e in (opening, lunch, placed))
    items = host_client.get(url(world.tournament, "calendar_publish_preview"), {"items": keys})
    warnings = {i["code"]: i["no_location"] for i in items.json()["items"]}
    assert warnings == {
        "Opening": "Opening does not have a location set.",
        "Lunch": "",
        "Briefing": "",
    }


def test_the_no_javascript_page_warns_and_publishes_without_location(host_client, world):
    row = item(world, "Award Ceremony")
    target = url(world.tournament, "team_event_publish") + f"?plain=1&items=event:{row.pk}"
    html = host_client.get(target).content.decode()
    assert "Award Ceremony does not have a location set." in html
    assert "Publish without location" in html
    row.refresh_from_db()
    response = host_client.post(
        target, {"ids": [row.pk], f"event_token_{row.pk}": row.updated_at.isoformat()}
    )
    assert response.status_code == 302
    assert TeamEvent.objects.get(pk=row.pk).publish_state == "published"
