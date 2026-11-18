"""Rooms are locations: the free-text place of a calendar item becomes a room column."""

import datetime
import json

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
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
            "kind": "interview",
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


def test_a_new_room_typed_on_the_form_becomes_a_column_under_rooms(host_client, tournament):
    assert _add(host_client, tournament, new_room="  Room B ").status_code == 302
    room = Field.objects.get(tournament=tournament, name="Room B")
    assert room.group == Field.Group.ROOM
    column, held = _column(host_client, tournament, room.pk)
    assert column["groupLabel"] == "Rooms" and held == ["Interview"]

    # The same name again, in other case, at the same time: the same room, so it is taken.
    taken = _add(host_client, tournament, new_room="room b")
    assert taken.status_code == 400 and "Room B" in taken.content.decode()
    assert TeamEvent.objects.count() == 1
    confirmed = _add(host_client, tournament, new_room="room b", confirm_overlaps="1")
    assert confirmed.status_code == 302
    assert Field.objects.filter(tournament=tournament, name__iexact="room b").count() == 1
    assert list(TeamEvent.objects.filter(fields=room).values_list("name", flat=True)) == [
        "Interview",
        "Interview",
    ]


@pytest.mark.parametrize("kind", ["soccer", "rescue"])
def test_an_existing_location_picked_on_the_form_holds_the_item(host_client, tournament, kind):
    location = (
        FieldFactory(tournament=tournament)
        if kind == "soccer"
        else RescueFieldFactory(tournament=tournament)
    )
    assert _add(host_client, tournament, tables=[location.pk]).status_code == 302
    assert TeamEvent.objects.get().field_ids == {location.pk}
    _column_row, held = _column(host_client, tournament, location.pk)
    assert held == ["Interview"]


def test_a_refused_batch_leaves_no_room_behind(host_client, tournament):
    response = _add(host_client, tournament, new_room="Room Q", items_json="[]")
    assert response.status_code == 400
    assert not Field.objects.filter(name="Room Q").exists()


BEFORE = [("core", "0075_field_group")]
AFTER = [("core", "0077_teamevent_place_rooms")]


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


@pytest.mark.django_db(transaction=True)
class TestMigrationPlacesToRooms:
    @pytest.fixture
    def old_apps(self):
        apps = _migrate(BEFORE)
        yield apps
        executor = MigrationExecutor(connection)
        if AFTER[0] not in executor.loader.applied_migrations:
            for model in ("TeamEvent", "Field", "League", "Tournament"):
                apps.get_model("core", model).objects.all().delete()
        _migrate(executor.loader.graph.leaf_nodes())

    def test_places_become_one_room_per_name_and_fields_keep_their_own_leagues(self, old_apps):
        Tournament = old_apps.get_model("core", "Tournament")
        League = old_apps.get_model("core", "League")
        OldField = old_apps.get_model("core", "Field")
        OldEvent = old_apps.get_model("core", "TeamEvent")
        day = datetime.date(2030, 3, 14)
        tournament = Tournament.objects.create(
            name="T", slug="t-rooms", region="germany", start_date=day, end_date=day
        )
        soccer = League.objects.create(tournament=tournament, name="S", abbrev="SOC", order=1)
        rescue = League.objects.create(
            tournament=tournament, name="R", abbrev="RES", order=2, league_type="rescue"
        )
        pitch = OldField.objects.create(tournament=tournament, name="Field 1", short_name="F1")
        pitch.leagues.set([soccer, rescue])
        start = datetime.datetime(2030, 3, 14, 10, tzinfo=datetime.UTC)
        end = start + datetime.timedelta(minutes=30)

        def event(name, place, **extra):
            return OldEvent.objects.create(
                tournament=tournament, name=name, starts_at=start, ends_at=end, place=place, **extra
            )

        first = event("A", "Room B", published_snapshot={"place": "Room B", "tables": []})
        second = event("B", " room b ")
        on_pitch = event("C", "field 1")
        nowhere = event("D", "")

        new_apps = _migrate(AFTER)

        Field_ = new_apps.get_model("core", "Field")
        TeamEvent_ = new_apps.get_model("core", "TeamEvent")
        rooms = list(Field_.objects.filter(tournament_id=tournament.pk, group="room"))
        assert [(r.name, r.short_name) for r in rooms] == [("Room B", "Room B")]
        room = rooms[0]

        def held(row):
            return [f.pk for f in TeamEvent_.objects.get(pk=row.pk).fields.all()]

        assert held(first) == held(second) == [room.pk]
        assert held(on_pitch) == [pitch.pk]
        assert held(nowhere) == []
        assert TeamEvent_.objects.get(pk=first.pk).published_snapshot == {"tables": [room.pk]}
        kept = Field_.objects.get(pk=pitch.pk)
        assert [lg.abbrev for lg in kept.leagues.all()] == ["SOC"]


# --- Venue-wide items keep their location; bands follow the location groups ----------------


def _event(client, tournament, name):
    data = client.get(_url("calendar_data", tournament)).json()
    return next(e for e in data["events"] if e["name"] == name)


def test_a_lunch_keeps_its_room_and_is_still_a_band_over_every_column(host_client, tournament):
    pitch = FieldFactory(tournament=tournament, name="Pitch")
    response = _add(host_client, tournament, name="Lunch", kind="lunch", new_room="Cafeteria")
    assert response.status_code == 302
    cafeteria = Field.objects.get(tournament=tournament, name="Cafeteria")
    assert TeamEvent.objects.get().field_ids == {cafeteria.pk}
    lunch = _event(host_client, tournament, "Lunch")
    assert lunch["venue"] is True and lunch["locations"] == [cafeteria.pk]
    assert set(lunch["tables"]) == {pitch.pk, cafeteria.pk}


@pytest.mark.parametrize(
    ("audience", "banded"),
    [("league", {"Pitch"}), ("everyone", {"Pitch", "Line 1", "Room A"})],
)
def test_a_band_without_a_location_covers_the_groups_of_its_leagues(
    host_client, tournament, audience, banded
):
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
    who = [f"l:teams:{soccer.pk}"] if audience == "league" else ["everyone"]
    assert (
        _add(host_client, tournament, name="Lunch", kind="lunch", audience=who).status_code == 302
    )
    lunch = _event(host_client, tournament, "Lunch")
    assert {columns[t] for t in lunch["tables"]} == banded


# --- Rooms and other locations on the tournament Fields page ---------------------------------


def _locations_post(client, tournament, location, **data):
    url = reverse("tournament:location_all", kwargs={"slug": tournament.slug, "pk": location.pk})
    return client.post(url, data, follow=True)


def test_the_fields_page_renames_and_deletes_rooms(host_client, tournament):
    room = FieldFactory(tournament=tournament, group="room", name="Rom B", short_name="Rom B")
    other = FieldFactory(tournament=tournament, group="other", name="Stage", short_name="Stage")
    page = host_client.get(_url("field_list_all", tournament)).content.decode()
    assert "Rooms and other locations" in page and "Rom B" in page and "Stage" in page

    renamed = _locations_post(host_client, tournament, room, action="rename", name=" Room  B ")
    assert "Renamed Rom B to Room B." in renamed.content.decode()
    room.refresh_from_db()
    assert room.name == "Room B"
    taken = _locations_post(host_client, tournament, room, action="rename", name="stage")
    assert "already in use" in taken.content.decode()
    room.refresh_from_db()
    assert room.name == "Room B"

    assert _add(host_client, tournament, tables=[room.pk]).status_code == 302
    kept = _locations_post(host_client, tournament, room, action="delete")
    assert "Room B is not deleted: it is used by 1 calendar item." in kept.content.decode()
    assert Field.objects.filter(pk=room.pk).exists()
    gone = _locations_post(host_client, tournament, other, action="delete")
    assert "Deleted Stage." in gone.content.decode()
    assert not Field.objects.filter(pk=other.pk).exists()


def test_a_soccer_field_is_not_renamed_through_the_locations_route(host_client, tournament):
    pitch = FieldFactory(tournament=tournament, name="Pitch")
    response = _locations_post(host_client, tournament, pitch, action="rename", name="X")
    assert response.status_code == 404
    pitch.refresh_from_db()
    assert pitch.name == "Pitch"
