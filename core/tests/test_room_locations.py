"""Rooms are locations: a room set up for a calendar item is a column like any other."""

import json

import pytest
from django.urls import reverse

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
            "kind": "interview",
            "when": "once",
            "length": 30,
            "audience": ["everyone"],
            "items_json": json.dumps([item]),
            **form,
        },
    )


def _event(client, tournament, name):
    data = client.get(_url("calendar_data", tournament)).json()
    return next(e for e in data["events"] if e["name"] == name)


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
        response = _add(host_client, tournament, name=name, kind="lunch", audience=who)
        assert response.status_code == 302
        lunch = _event(host_client, tournament, name)
        assert {columns[t] for t in lunch["tables"]} == banded, name


# --- Rooms and other locations on the Fields & rooms page --------------------------------
