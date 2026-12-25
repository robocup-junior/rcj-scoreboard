"""What the forms of the venue requirements accept."""

import pytest

from core.locreq.forms import ReqItemForm, ReqLineForm, ReqNodeForm, ReqTeamEstimateForm
from core.locreq.models import ReqItem, ReqItemType, ReqTeamEstimate

pytestmark = pytest.mark.django_db

LINE = {
    "quantity": "1",
    "unit": "pcs",
    "basis": "fixed",
    "per_n": "1",
    "spare": "0",
    "reach": "here",
    "place": "general",
    "provider": "loc",
    "priority": "must",
}


def _line_form(venue, node="Line", part_of=None, **data):
    return ReqLineForm({**LINE, **data}, node=venue.node(node), part_of=part_of)


def _item(venue, name):
    return ReqItem.objects.get(tournament=venue.tournament, name=name)


def _furniture(venue):
    return ReqItemType.objects.get(tournament=venue.tournament, name="Furniture")


def test_a_new_item_joins_the_list_with_its_type(venue):
    form = _line_form(venue, new_item=" Net ", new_item_type=_furniture(venue).pk)

    assert form.is_valid(), form.errors
    line = form.save()

    assert (line.item.name, line.item.type.name) == ("Net", "Furniture")


def test_a_new_item_named_like_one_on_the_list_is_that_item(venue):
    form = _line_form(venue, new_item="chair")

    assert form.is_valid(), form.errors

    assert form.save().item == _item(venue, "Chair")
    assert ReqItem.objects.filter(tournament=venue.tournament).count() == 6


@pytest.mark.parametrize(
    "data, field, message",
    [
        ({}, "item", "Pick an item or name a new one."),
        ({"item": "Chair", "new_item": "Net"}, "new_item", "not both."),
        ({"new_item": "Net"}, "new_item_type", "Pick the type of the new item."),
        ({"new_item": "table"}, "new_item", "Table is on the list but no longer offered."),
        ({"item": "Table"}, "item", ""),  # no longer offered: not among the choices
        ({"item": "Chair", "place": ""}, "place", "Pick where it is needed."),
        ({"item": "Chair", "reach": "leagues"}, "reach", ""),  # a league's line stays below it
    ],
)
def test_a_line_that_is_refused(venue, data, field, message):
    table = _item(venue, "Table")
    table.is_active = False
    table.save()
    if "item" in data:
        data = {**data, "item": _item(venue, data["item"]).pk}

    form = _line_form(venue, **data)

    assert not form.is_valid()
    assert message in " ".join(form.errors[field])


def test_a_line_for_every_area_is_needed_at_the_area(venue):
    form = _line_form(venue, item=_item(venue, "Chair").pk, reach="areas", place="")

    assert form.is_valid(), form.errors

    assert form.save().place == "area"


def test_a_line_of_an_area_asks_neither_reach_nor_place(venue):
    form = _line_form(venue, node="Arena", item=_item(venue, "Lamp").pk, basis="area")

    assert not {"reach", "place"} & set(form.fields)
    assert form.is_valid(), form.errors
    line = form.save()

    # Lamp is a league's own item: so is a new line with it, until someone says otherwise.
    assert (line.reach, line.place, line.league_specific) == ("here", "area", True)


def test_a_part_follows_its_line(venue):
    table = venue.line("Line", "Table")
    form = _line_form(venue, part_of=table, item=_item(venue, "Socket").pk, quantity="2")

    assert not {"basis", "per_n", "reach", "place"} & set(form.fields)
    assert form.is_valid(), form.errors
    part = form.save()

    assert (part.basis, part.place) == ("parent", "team_area")
    assert venue.reload().total(part) == 26  # 2 for each of 13 tables


def test_a_part_moves_with_its_line(venue):
    socket = venue.line("Example Cup", "Socket")
    data = {**LINE, "item": socket.item_id, "reach": "areas", "place": ""}
    form = ReqLineForm(data, instance=socket, node=socket.node)

    assert form.is_valid(), form.errors
    form.save()

    venue.reload()
    lead = venue.line("Example Cup", "Extension lead", part=True)
    assert (lead.reach, lead.place) == ("areas", "area")
    assert venue.tree.total(lead) == 2  # one at Arena and one at Field, as its socket


# --- levels, leagues and competition areas -------------------------------------------------


def _node_form(venue, parent, kind, **data):
    tree, parent = venue.tree, venue.node(parent)
    return ReqNodeForm(
        data, owner=parent, kind=kind, tournament=venue.tournament, league=tree.league_of(parent)
    )


@pytest.mark.parametrize(
    "parent, kind, data, field",
    [
        ("Junior", "league", {"name": "line", "short_name": "L2"}, "name"),  # taken, any case
        ("Line", "area", {"name": "Ring", "count": "2", "count_min": "3"}, "count_min"),
        ("Line", "area", {"name": "Ring", "count": "0"}, "count"),
        ("Line", "area", {"name": "Ring", "count": "1", "divisions": ["All teams"]}, "divisions"),
    ],
)
def test_a_node_that_is_refused(venue, parent, kind, data, field):
    if "divisions" in data:  # a division of another league
        labels = data["divisions"]
        rows = ReqTeamEstimate.objects.filter(node__tournament=venue.tournament, label__in=labels)
        data = {**data, "divisions": [row.pk for row in rows]}

    form = _node_form(venue, parent, kind, **data)

    assert not form.is_valid()
    assert field in form.errors


def test_a_name_is_free_below_another_node(venue):
    form = _node_form(venue, "Soccer", "area", name="Arena", count="1")

    assert form.is_valid(), form.errors
    area = form.save()

    assert (area.kind, area.parent.name, area.tournament) == ("area", "Soccer", venue.tournament)


# --- team numbers --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "low, expected, high, valid",
    [(2, 5, 9, True), (5, 5, 5, True), (6, 5, 9, False), (2, 10, 9, False)],
)
def test_expected_teams_lie_between_the_fewest_and_the_most(venue, low, expected, high, valid):
    data = {
        "label": "Masters",
        "registered_last_season": "0",
        "teams_min": low,
        "teams_expected": expected,
        "teams_max": high,
        "members_per_team": "3.5",
    }

    form = ReqTeamEstimateForm(data, owner=venue.node("Line"))

    assert form.is_valid() is valid, form.errors
    assert ("teams_expected" in form.errors) is not valid


def test_a_team_has_no_fewer_than_zero_members(venue):
    data = {
        "label": "Masters",
        "registered_last_season": "0",
        "teams_min": 2,
        "teams_expected": 5,
        "teams_max": 9,
        "members_per_team": "-4.5",
    }

    form = ReqTeamEstimateForm(data, owner=venue.node("Line"))

    assert "members_per_team" in form.errors


# --- the item list -------------------------------------------------------------------------


def test_an_item_is_on_the_list_once(venue):
    data = {"name": "CHAIR", "type": _furniture(venue).pk, "is_active": "on"}

    form = ReqItemForm(data, owner=venue.tournament)

    assert not form.is_valid()
    assert form.errors["name"] == ["There is already an item with this name."]
