"""A calendar item dragged from one location's column onto another moves there (#553): any
location, a room or a rescue field alike."""

import json

import pytest
from django.urls import reverse

from core.models import Field, TeamEvent
from soccer.tests.scheduling_helpers import at

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("group", "name"),
    [(Field.Group.ROOM, "Room 2"), (Field.Group.RESCUE, "Line A")],
    ids=["to_another_room", "to_a_rescue_field"],
)
def test_dropping_an_item_on_another_location_moves_it_there(host_client, tournament, group, name):
    room = Field.objects.create(
        tournament=tournament, name="Room 1", short_name="R1", group=Field.Group.ROOM
    )
    target = Field.objects.create(tournament=tournament, name=name, short_name=name, group=group)
    item = TeamEvent.objects.create(
        tournament=tournament,
        name="Briefing",
        starts_at=at(tournament, 10),
        ends_at=at(tournament, 10, 30),
    )
    item.fields.set([room])

    response = host_client.post(
        reverse("tournament:calendar_event_move", kwargs={"slug": tournament.slug}),
        json.dumps(
            {
                "event": item.pk,
                "token": TeamEvent.objects.get(pk=item.pk).updated_at.isoformat(),
                "start": at(tournament, 11).strftime("%Y-%m-%dT%H:%M"),
                "from": room.pk,
                "table": target.pk,
            }
        ),
        content_type="application/json",
    )

    assert response.status_code == 200, response.content
    data = host_client.get(
        reverse("tournament:calendar_data", kwargs={"slug": tournament.slug})
    ).json()
    (shown,) = [e for e in data["events"] if e["id"] == item.pk]
    assert shown["held"] == [target.pk]
    assert shown["startLocal"].endswith("11:00")


def _move(client, tournament, item, source, target, **extra):
    return client.post(
        reverse("tournament:calendar_event_move", kwargs={"slug": tournament.slug}),
        json.dumps(
            {
                "event": item.pk,
                "token": TeamEvent.objects.get(pk=item.pk).updated_at.isoformat(),
                "start": at(tournament, 10).strftime("%Y-%m-%dT%H:%M"),
                "from": source.pk,
                "table": target.pk,
                **extra,
            }
        ),
        content_type="application/json",
    )


def _room(tournament, n):
    return Field.objects.create(
        tournament=tournament, name=f"Room {n}", short_name=f"R{n}", group=Field.Group.ROOM
    )


def _item(tournament, name, *rooms):
    item = TeamEvent.objects.create(
        tournament=tournament,
        name=name,
        starts_at=at(tournament, 10),
        ends_at=at(tournament, 10, 30),
    )
    item.fields.set(rooms)
    return item


def test_a_location_held_by_another_item_then_asks_and_moves_when_confirmed(
    host_client, tournament
):
    one, two = _room(tournament, 1), _room(tournament, 2)
    item = _item(tournament, "Briefing", one)
    _item(tournament, "Interview", two)

    asked = _move(host_client, tournament, item, one, two)
    assert asked.status_code == 409 and asked.json()["needs_confirm"]
    assert [f.pk for f in TeamEvent.objects.get(pk=item.pk).fields.all()] == [one.pk]

    moved = _move(host_client, tournament, item, one, two, confirm={"overlaps": True})
    assert moved.status_code == 200, moved.content
    assert [f.pk for f in TeamEvent.objects.get(pk=item.pk).fields.all()] == [two.pk]


def test_dropping_on_a_location_the_item_already_holds_is_refused(host_client, tournament):
    one, two = _room(tournament, 1), _room(tournament, 2)
    item = _item(tournament, "Briefing", one, two)

    response = _move(host_client, tournament, item, one, two)

    assert response.status_code == 400
    assert "Briefing already holds Room 2." in response.json()["error"]
    assert {f.pk for f in TeamEvent.objects.get(pk=item.pk).fields.all()} == {one.pk, two.pk}
