"""Rooms are locations: a room set up for a calendar item is a column like any other."""

import json

import pytest
from django.urls import reverse

from core.models import Field, TeamEvent
from core.tests.factories import FieldFactory
from rescue.tests.factories import RescueFieldFactory

pytestmark = pytest.mark.django_db


def _url(name, tournament):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug})


def _add(client, tournament, **form):
    day = tournament.start_date.isoformat()
    item = {"start": f"{day}T10:00", "end": f"{day}T10:30", "tables": []}
    return client.post(
        _url("team_event_create", tournament),
        {
            "name": "Interview",
            "categories": ["interview"],
            "when": "once",
            "length": 30,
            "audience": ["everyone"],
            "items_json": json.dumps([item]),
            **form,
        },
    )


def _column(client, tournament, location_id):
    data = client.get(_url("calendar_data", tournament)).json()
    column = next(t for t in data["tables"] if t["id"] == location_id)
    held = [e["name"] for e in data["events"] if location_id in e["held"]]
    return column, held


def _event(client, tournament, name):
    data = client.get(_url("calendar_data", tournament)).json()
    return next(e for e in data["events"] if e["name"] == name)


@pytest.mark.sweep
def test_calendar_items_hold_their_locations_and_never_create_one(host_client, tournament):
    """One tournament, a calendar post per location kind and a calendar read after each."""
    # The old free-text "new room" field is gone: a name posted with the item adds nothing.
    assert _add(host_client, tournament, new_room="Room Q").status_code == 302
    assert not Field.objects.filter(tournament=tournament).exists()
    assert TeamEvent.objects.get().field_ids == set()

    # A room set up from a calendar item is a column under Rooms.
    response = host_client.post(
        _url("locations_add", tournament),
        {"from": "item", "group": "room", "prefix": "  Room   B ", "count": "1"},
    )
    assert response.status_code == 200
    room = Field.objects.get(tournament=tournament, name="Room B")
    assert room.group == Field.Group.ROOM
    assert _add(host_client, tournament, tables=[room.pk]).status_code == 302
    column, held = _column(host_client, tournament, room.pk)
    assert column["groupLabel"] == "Rooms" and held == ["Interview"]

    # An existing location picked on the form holds the item, soccer or Rescue alike.
    for location in (
        FieldFactory(tournament=tournament),
        RescueFieldFactory(tournament=tournament),
    ):
        assert _add(host_client, tournament, tables=[location.pk]).status_code == 302
        assert TeamEvent.objects.latest("pk").field_ids == {location.pk}
        _column_row, held = _column(host_client, tournament, location.pk)
        assert held == ["Interview"]

    # A lunch keeps its room and is still a band over every column.
    cafeteria = FieldFactory(
        tournament=tournament, group="room", name="Cafeteria", short_name="Cafeteria"
    )
    response = _add(
        host_client, tournament, name="Lunch", categories=["lunch"], tables=[cafeteria.pk]
    )
    assert response.status_code == 302
    assert TeamEvent.objects.latest("pk").field_ids == {cafeteria.pk}
    lunch = _event(host_client, tournament, "Lunch")
    assert lunch["venue"] is True and lunch["locations"] == [cafeteria.pk]
    assert set(lunch["tables"]) == set(Field.objects.values_list("pk", flat=True))


def test_a_band_without_a_location_covers_the_groups_of_its_leagues(host_client, tournament):
    from core.tests.factories import LeagueFactory

    soccer = LeagueFactory(tournament=tournament, abbrev="SOC")
    LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    columns = {
        f.pk: f.name
        for f in (
            FieldFactory(tournament=tournament, name="Pitch"),
            RescueFieldFactory(tournament=tournament, name="Line 1"),
            FieldFactory(tournament=tournament, group="room", name="Room A", short_name="Room A"),
        )
    }
    for name, who, banded in [
        ("Soccer lunch", [f"l:teams:{soccer.pk}"], {"Pitch"}),
        ("Lunch for all", ["everyone"], {"Pitch", "Line 1", "Room A"}),
    ]:
        response = _add(host_client, tournament, name=name, categories=["lunch"], audience=who)
        assert response.status_code == 302
        lunch = _event(host_client, tournament, name)
        assert {columns[t] for t in lunch["tables"]} == banded, name


# --- Rooms and other locations on the Fields & rooms page --------------------------------


def _locations_post(client, tournament, location, **data):
    return client.post(_url("locations", tournament), {"pk": location.pk, **data}, follow=True)


@pytest.mark.sweep
def test_the_fields_page_renames_and_deletes_rooms(host_client, tournament):
    room = FieldFactory(tournament=tournament, group="room", name="Rom B", short_name="Rom B")
    other = FieldFactory(tournament=tournament, group="other", name="Stage", short_name="Stage")
    page = host_client.get(_url("locations", tournament))
    names = {loc["name"] for loc in page.context["panel_data"]["locations"]}
    assert {"Rom B", "Stage"} <= names

    renamed = _locations_post(host_client, tournament, room, action="save", name=" Room  B ")
    assert "Saved Room B." in renamed.content.decode()
    room.refresh_from_db()
    assert room.name == "Room B"
    taken = _locations_post(host_client, tournament, room, action="save", name="stage")
    assert "already in use" in taken.context["panel_data"]["panel"]["error"]
    room.refresh_from_db()
    assert room.name == "Room B"

    assert _add(host_client, tournament, tables=[room.pk]).status_code == 302
    kept = _locations_post(host_client, tournament, room, action="delete")
    assert "Room B is not deleted: it is used by 1 calendar item (Interview)." in (
        kept.content.decode()
    )
    assert Field.objects.filter(pk=room.pk).exists()
    gone = _locations_post(host_client, tournament, other, action="delete")
    assert "Deleted Stage." in gone.content.decode()
    assert not Field.objects.filter(pk=other.pk).exists()
