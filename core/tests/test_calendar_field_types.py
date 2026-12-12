"""The calendar's Field types filter (CA-026): every field type of the tournament, used or not,
several at once; the same filter on the Fields & rooms page, rescue fields like soccer fields
(LF-055)."""

import re

import pytest
from django.http import QueryDict
from django.urls import reverse

from core.calendar.filters import field_state, parse
from core.fields import types as field_types
from core.models import Field
from core.tests.factories import FieldFactory
from tests.helpers import calendar_world, data_of, event, page

pytestmark = pytest.mark.django_db


@pytest.fixture
def w(tournament, league, stage):
    return calendar_world(tournament, league, stage)


def type_options(html):
    """``[(code, ticked)]`` of the page's Field types pick list, in order."""
    tags = re.findall(r'<input[^>]*name="field_types"[^>]*>', html)
    return [(re.search(r'value="([^"]*)"', t).group(1), " checked" in t) for t in tags]


def states(response):
    return {r["item"]: r["state"] for d in response.context["rows"] for r in d["rows"]}


def test_the_filter_offers_every_field_type_used_unused_renamed_and_added(host_client, w):
    arena = field_types.add_type(w.t, "Arena", group="rescue")
    field_types.rename_type(arena, "Big arena")
    field_types.add_type(w.t, "Mini", group="soccer")
    w.f1.table_type = "1v1"
    w.f1.save()

    response = host_client.get(page(w.t))

    assert data_of(response)["fieldTypes"] == [
        {"code": "1v1", "name": "Soccer 1v1", "group": "soccer"},
        {"code": "2v2", "name": "Soccer 2v2", "group": "soccer"},
        {"code": "mini", "name": "Mini", "group": "soccer"},
        {"code": "other", "name": "Other", "group": "soccer"},
        {"code": "line", "name": "Line", "group": "rescue"},
        {"code": "maze", "name": "Maze", "group": "rescue"},
        {"code": "arena", "name": "Big arena", "group": "rescue"},
    ]
    assert type_options(response.content.decode()) == [
        (code, False) for code in ("1v1", "2v2", "mini", "other", "line", "maze", "arena")
    ]


def test_several_picked_types_keep_their_items_and_stay_in_the_page(host_client, w):
    w.f1.table_type = "1v1"
    w.f1.save()
    w.f2.table_type = "2v2"
    w.f2.save()
    nowhere = event(w.t)

    response = host_client.get(page(w.t, view="list", field_type="1v1,line,nonsense"))

    assert response.context["page_state"]["fieldTypes"] == ["1v1", "line"]
    found = states(response)
    assert found[f"match:{w.m1.pk}"] == "show"
    assert found[f"match:{w.m2.pk}"] == "hide"
    assert found[f"event:{nowhere.pk}"] == "show"  # on no location: kept
    assert ("1v1", True) in type_options(response.content.decode())
    assert ("line", True) in type_options(response.content.decode())

    both = host_client.get(page(w.t, view="list") + "&field_type=1v1&field_type=2v2")
    assert set(states(both).values()) == {"show"}


def test_an_item_stays_when_one_of_its_locations_has_a_picked_type(host_client, w):
    w.f1.table_type = "1v1"
    w.f1.save()
    room = FieldFactory(tournament=w.t, group=Field.Group.ROOM, name="Interview room")
    shared = event(w.t, field=w.f1, name="Briefing")
    shared.fields.add(room)
    in_room = event(w.t, field=room, name="Interviews", hour=15)

    found = states(host_client.get(page(w.t, view="list", field_type="1v1")))

    assert found[f"event:{shared.pk}"] == "show"
    assert found[f"event:{in_room.pk}"] == "hide"  # a room has no type


def test_a_referee_count_block_is_on_no_location_and_stays():
    state = parse(QueryDict("field_type=1v1"))
    assert field_state(state, {"table": -1, "locations": []}, {}) == "show"
    assert field_state(state, {"table": None}, {}) == "show"
    assert field_state(state, {"table": 4}, {4: "2v2"}) == "hide"
    assert field_state(parse(QueryDict()), {"table": 4}, {4: "2v2"}) == "show"


def test_fields_and_rooms_has_the_filter_for_rescue_fields_and_a_save_keeps_it(
    host_client, tournament
):
    arena = FieldFactory(
        tournament=tournament, group=Field.Group.RESCUE, name="Arena A", table_type="maze"
    )
    url = reverse("tournament:locations", kwargs={"slug": tournament.slug})

    response = host_client.get(url + "?field_type=maze")

    options = type_options(response.content.decode())
    assert ("maze", True) in options
    assert ("line", False) in options
    assert data_of(response)["locationTypes"][str(arena.pk)] == "maze"

    saved = host_client.post(
        url,
        {
            "action": "save",
            "pk": arena.pk,
            "name": "Arena B",
            "table_type": "maze",
            "field_type": "maze",
        },
    )
    assert saved.status_code == 302
    assert "field_type=maze" in saved.url
