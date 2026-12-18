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


@pytest.mark.parametrize(
    ("name", "short"),
    [("Line A", "Line A"), ("Maze arena by the main stage", "Maze arena by the ma")],
)
def test_a_rescue_field_without_a_number_is_a_column_under_rescue_fields(
    host_client, tournament, name, short
):
    _rescue_stage(tournament)
    field = RescueFieldFactory(tournament=tournament, name="Line 1", short_name="L1")
    response = _panel(
        host_client,
        tournament,
        {"action": "save", "pk": field.pk, "name": name, "short_name": short, "table_type": "line"},
    )
    assert response.status_code == 302

    column = next(t for t in _calendar_data(host_client, tournament)["tables"] if t["name"] == name)
    assert (column["groupLabel"], column["short"]) == ("Rescue fields", short)


@pytest.mark.parametrize(("name", "short"), [("Main", "M"), ("Centre court", "CC")])
def test_a_soccer_field_still_needs_a_number(host_client, tournament, league, name, short):
    field = FieldFactory(tournament=tournament, name="Field 1", short_name="F1")
    response = _panel(
        host_client,
        tournament,
        {"action": "save", "pk": field.pk, "name": name, "short_name": short, "table_type": "1v1"},
    )
    assert response.status_code == 400
    error = response.context["panel_data"]["panel"]["error"]
    assert "Field name must contain a number." in error
    assert "Field short name must contain a number." in error
    field.refresh_from_db()
    assert field.name == "Field 1"


@pytest.mark.parametrize("sport", ["soccer", "rescue"])
def test_adding_in_a_sports_group_makes_locations_of_its_own_kind(host_client, tournament, sport):
    league = LeagueFactory(tournament=tournament, abbrev="LG", league_type=sport)
    code = "1v1" if sport == "soccer" else "line"
    response = host_client.post(
        reverse("tournament:locations_add", kwargs={"slug": tournament.slug}),
        {
            "group": sport,
            "table_type": code,
            "prefix": "Arena",
            "count": "1",
            "leagues": [league.pk],
        },
    )
    assert response.status_code == 302
    assert tournament.fields.get(name="Arena 1").group == sport


def test_a_run_sits_on_its_rescue_field_not_on_a_soccer_table_with_the_same_id(
    host_client, tournament, league
):
    soccer_table = FieldFactory(tournament=tournament, name="Field 1")
    stage = _rescue_stage(tournament)
    line_a = RescueFieldFactory(tournament=tournament, name="Line A")
    start = datetime.datetime.combine(
        tournament.start_date, datetime.time(10), tzinfo=tournament_tz(tournament)
    )
    run = RescueRunFactory(stage=stage, field=line_a, start_time=start, map=None)

    data = _calendar_data(host_client, tournament)
    shown = next(m for m in data["matches"] if m["kind"] == "run" and m["id"] == run.pk)
    assert shown["table"] == line_a.pk != soccer_table.pk
    assert {t["id"] for t in data["tables"]} == {soccer_table.pk, line_a.pk}


@pytest.mark.parametrize("with_item", [True, False])
def test_a_rescue_column_without_rescue_leagues_shows_only_under_a_calendar_item(
    client_for, tournament, league, with_item
):
    line_a = RescueFieldFactory(tournament=tournament, name="Line A")
    if with_item:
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

    # A soccer committee neither sees a rescue league nor may set this field's hours.
    data = _calendar_data(client_for("soccer.committee"), tournament)
    assert (line_a.pk in {t["id"] for t in data["tables"]}) is with_item


# --- A room set up from a calendar item (the new tab, from=item) -------------------------


def _item_add(client, tournament, **data):
    return client.post(
        reverse("tournament:locations_add", kwargs={"slug": tournament.slug}),
        {"from": "item", "group": "room", "count": "1", **data},
    )


def test_a_room_from_a_calendar_item_keeps_its_name_as_typed(host_client, tournament):
    FieldFactory(tournament=tournament, group="room", name="Room 1", short_name="Room 1")
    page = host_client.get(
        reverse("tournament:locations_add", kwargs={"slug": tournament.slug}),
        {"sport": "rooms", "from": "item", "name": "Room  B"},
    )
    assert page.status_code == 200
    assert page.context["add_data"]["values"]["prefix"] == "Room B"
    assert [g["group"] for g in page.context["add_data"]["groups"]] == ["room"]

    response = _item_add(host_client, tournament, prefix="Room B")
    assert response.status_code == 200
    room = tournament.fields.get(name="Room B")  # no number, though "Room 1" exists
    assert room.group == "room"


def test_the_saved_page_hands_the_room_back_and_links_to_the_item(host_client, tournament):
    back = reverse("tournament:team_event_create", kwargs={"slug": tournament.slug}) + "?day=1"
    response = _item_add(host_client, tournament, prefix="Room B", next=back)
    room = tournament.fields.get(name="Room B")
    assert response.context["added"] == {
        "type": "rcj:location-added",
        "id": room.pk,
        "label": "Room B",
    }
    html = response.content.decode()
    assert "Room B is added" in html
    assert f'href="{back.replace("&", "&amp;")}" data-loc-back' in html
    assert "Back to the calendar item" in html


def test_a_room_from_a_calendar_item_must_be_one_with_a_new_name(host_client, tournament):
    FieldFactory(tournament=tournament, group="room", name="Room B", short_name="RB")
    taken = _item_add(host_client, tournament, prefix=" room   b ")
    assert taken.status_code == 400
    assert "'Room B' is already in use; pick another name." in taken.context["error"]
    several = _item_add(host_client, tournament, prefix="Hall", count="2")
    assert several.status_code == 400
    assert "Only one location" in several.context["error"]
    assert tournament.fields.count() == 1


def test_a_stored_name_with_more_spaces_is_the_same_name(host_client, tournament):
    # An import keeps a name as it came.
    FieldFactory(tournament=tournament, group="room", name="Room  B", short_name="RB")
    taken = _item_add(host_client, tournament, prefix="room B")
    assert taken.status_code == 400
    assert "'Room  B' is already in use; pick another name." in taken.context["error"]
    assert list(tournament.fields.values_list("name", flat=True)) == ["Room  B"]


def test_a_room_from_a_calendar_item_asks_for_a_name(host_client, tournament):
    empty = _item_add(host_client, tournament, prefix=" ")
    assert empty.status_code == 400
    assert empty.context["error"] == "Enter a name."
    assert not tournament.fields.exists()


def test_only_who_may_add_rooms_sets_one_up_from_a_calendar_item(client_for, tournament):
    url = reverse("tournament:locations_add", kwargs={"slug": tournament.slug})
    client = client_for("soccer.committee")
    assert client.get(url, {"from": "item", "name": "Room B"}).status_code == 403
    assert _item_add(client, tournament, prefix="Room B").status_code == 403
    assert not tournament.fields.exists()
