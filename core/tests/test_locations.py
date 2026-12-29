"""Locations: soccer fields, rescue fields, rooms and other places in one list."""

import pytest
from django.urls import reverse

from core.tests.factories import FieldFactory

pytestmark = pytest.mark.django_db


# --- A room set up from a calendar item (the new tab, from=item) -------------------------


def _item_add(client, tournament, **data):
    return client.post(
        reverse("tournament:locations_add", kwargs={"slug": tournament.slug}),
        {"from": "item", "group": "room", "count": "1", **data},
    )


def test_a_room_set_up_from_a_calendar_item(host_client, client_for, tournament):
    add_url = reverse("tournament:locations_add", kwargs={"slug": tournament.slug})
    FieldFactory(tournament=tournament, group="room", name="Room 1", short_name="Room 1")
    # A name as typed: no number, though "Room 1" exists.
    page = host_client.get(add_url, {"sport": "rooms", "from": "item", "name": "Room  B"})
    assert page.status_code == 200
    assert page.context["add_data"]["values"]["prefix"] == "Room B"
    assert [g["group"] for g in page.context["add_data"]["groups"]] == ["room"]
    back = reverse("tournament:team_event_create", kwargs={"slug": tournament.slug}) + "?day=1"
    response = _item_add(host_client, tournament, prefix="Room B", next=back)
    assert response.status_code == 200
    room = tournament.fields.get(name="Room B")
    assert room.group == "room"
    # The saved page hands the room back and links to the item.
    assert response.context["added"] == {
        "type": "rcj:location-added",
        "id": room.pk,
        "label": "Room B",
    }
    html = response.content.decode()
    assert "Room B is added" in html
    assert f'href="{back.replace("&", "&amp;")}" data-loc-back' in html
    assert "Back to the calendar item" in html

    # It must be one location with a new name.
    taken = _item_add(host_client, tournament, prefix=" room   b ")
    assert taken.status_code == 400
    assert "'Room B' is already in use; pick another name." in taken.context["error"]
    several = _item_add(host_client, tournament, prefix="Hall", count="2")
    assert several.status_code == 400
    assert "Only one location" in several.context["error"]
    # A stored name with more spaces (an import keeps a name as it came) is the same name.
    FieldFactory(tournament=tournament, group="room", name="Hall  C", short_name="HC")
    taken = _item_add(host_client, tournament, prefix="hall C")
    assert taken.status_code == 400
    assert "'Hall  C' is already in use; pick another name." in taken.context["error"]
    empty = _item_add(host_client, tournament, prefix=" ")
    assert empty.status_code == 400
    assert empty.context["error"] == "Enter a name."
    assert sorted(tournament.fields.values_list("name", flat=True)) == [
        "Hall  C",
        "Room 1",
        "Room B",
    ]

    # Only who may add rooms sets one up.
    committee = client_for("soccer.committee")
    assert committee.get(add_url, {"from": "item", "name": "Room C"}).status_code == 403
    assert _item_add(committee, tournament, prefix="Room C").status_code == 403
    assert not tournament.fields.filter(name="Room C").exists()
