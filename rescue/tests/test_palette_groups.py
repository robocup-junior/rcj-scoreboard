"""The groups the map builder's palette pick list offers (``palette_groups``): the library's types of
the map's league and the map's own, grouped as the browser's palette groups them."""

import pytest

from rescue.elements.schema import BUILTIN_TYPES, FLOOR_CHANGE
from rescue.elements.seeds import seed_types
from rescue.maps import format as map_format
from rescue.views.map_elements import _grouped, palette_groups

pytestmark = pytest.mark.sweep


def groups_of(league, own=()):
    document = map_format.empty(league)
    document["types"] = [*own]
    return palette_groups(document, _grouped([], league))


def test_a_map_is_offered_the_groups_of_its_own_league_only():
    maze = groups_of("maze")
    line = groups_of("line")
    assert "Maze common" in maze
    assert line == ["Line common"]
    assert not set(maze) & set(line)


def test_the_maps_own_types_come_first_and_add_their_group_with_the_palettes_fallbacks():
    mine = {
        **seed_types("line")["checkpoint"],
        "id": "mine",
        "group": "My group",
    }
    other = {**mine, "id": "plain", "group": ""}
    names = groups_of("line", [BUILTIN_TYPES[FLOOR_CHANGE], mine, other])
    assert names == ["Built in", "My group", "Other", "Line common"]


def test_a_group_is_listed_once_and_a_library_type_the_map_holds_adds_nothing():
    held = {**seed_types("line")["checkpoint"], "group": "Renamed"}
    names = groups_of("line", [held])
    assert names == ["Renamed", "Line common"]  # the others are still Line common
    assert len(names) == len(set(names))
