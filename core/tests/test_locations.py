"""Locations: soccer fields, rescue fields, rooms and other places in one list."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import TeamEvent, tournament_tz
from core.tests.factories import FieldFactory, LeagueFactory, StageFactory
from rescue.tests.factories import RescueFieldFactory, RescueRunFactory

pytestmark = pytest.mark.django_db


def _calendar_data(client, tournament):
    return client.get(reverse("tournament:calendar_data", kwargs={"slug": tournament.slug})).json()


def _rescue_league(tournament):
    return LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")


def _rescue_stage(tournament):
    return StageFactory(league=_rescue_league(tournament), league_app="rescue", stage_type="line")


def _panel(client, tournament, data):
    return client.post(reverse("tournament:locations", kwargs={"slug": tournament.slug}), data)


@pytest.mark.sweep  # every line it runs is covered by the other tests of the file's area
def test_locations_by_sport_on_the_calendar(host_client, client_for, tournament, league):
    stage = _rescue_stage(tournament)
    # A rescue field without a number is a column under "Rescue fields".
    field = RescueFieldFactory(tournament=tournament, name="Line 1", short_name="L1")
    name, short = "Maze arena by the main stage", "Maze arena by the ma"
    response = _panel(
        host_client,
        tournament,
        {"action": "save", "pk": field.pk, "name": name, "short_name": short, "table_type": "line"},
    )
    assert response.status_code == 302
    column = next(t for t in _calendar_data(host_client, tournament)["tables"] if t["name"] == name)
    assert (column["groupLabel"], column["short"]) == ("Rescue fields", short)

    line_a = RescueFieldFactory(tournament=tournament, name="Line A")
    start = datetime.datetime.combine(
        tournament.start_date, datetime.time(10), tzinfo=tournament_tz(tournament)
    )
    RescueRunFactory(stage=stage, field=line_a, start_time=start, map=None)

    # A rescue column without rescue leagues shows only under a calendar item: a soccer
    # committee neither sees a rescue league nor may set this field's hours.
    committee = client_for("soccer.committee")
    assert line_a.pk not in {t["id"] for t in _calendar_data(committee, tournament)["tables"]}
    start = datetime.datetime.combine(
        tournament.start_date, datetime.time(14), tzinfo=tournament_tz(tournament)
    )
    item = TeamEvent.objects.create(
        tournament=tournament,
        name="Briefing",
        kind="briefing",
        starts_at=start,
        ends_at=start + datetime.timedelta(minutes=30),
        published_at=timezone.now(),
    )
    item.fields.set([line_a])
    assert line_a.pk in {t["id"] for t in _calendar_data(committee, tournament)["tables"]}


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
