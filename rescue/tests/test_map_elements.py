"""The map builder's Elements mode on the server side: the placing rules (the same cases run in the
browser, tests/browser/test_rescue_map_builder.py), the map checks, what the judge taps, the
``elements`` a saved map keeps, and the palette the editor page draws from the stage's rule set."""

import copy
import json
import re
from pathlib import Path

import pytest

from rescue.maps import elements, legacy_editor
from rescue.maps.checks import check_map
from rescue.maps.taps import judge_taps
from rescue.models import RescueMap, RescueRun
from rescue.rules import library
from rescue.rules.layout import model as layout_model
from rescue.rules.layout.starter import starter
from rescue.rules.service import rule_set_for
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.graph_builder import GraphBuilder, new_node
from rescue.tests.maze_map_editor_helpers import _editor_post_data, _maze_stage
from rescue.tests.rules_helpers import host_client
from rescue.tests.views_helpers import (
    _cms_map_definition,
    _cms_maze_map_definition,
    _map_editor_url,
    _run_stage,
)

pytestmark = pytest.mark.django_db


def normalize_line_map_definition(data):
    """What the old editor makes of ``data``: its JSON as the map document keeps it."""
    return legacy_editor.to_editor(legacy_editor.from_editor(data, None))


def normalize_maze_map_definition(data):
    return legacy_editor.to_editor(legacy_editor.from_editor(data, None))


CASES = json.loads(
    (Path(__file__).parent / "fixtures/map_elements.json").read_text(encoding="utf-8")
)["cases"]
BUNDLED = {
    e["name"]: e["definition"]
    for e in json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
}
LINE_GRAPH = BUNDLED["Rescue Line 2026"]
MAZE_GRAPH = BUNDLED["Rescue Maze 2026"]


# --- placing ---------------------------------------------------------------------------------


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["name"])
def test_placing_follows_the_store_of_the_type(case):
    definition = copy.deepcopy(case["definition"])
    act = getattr(elements, case["op"])
    args = (definition, case["kind"], case["type"], case["tile"], case["edge"])
    if "error" in case["expect"]:
        with pytest.raises(elements.PlacementError, match=re.escape(case["expect"]["error"])):
            act(*args)
    else:
        act(*args)
        assert (
            elements.placements(definition, case["kind"], case["type"])
            == case["expect"]["placements"]
        )


# --- the elements a saved map keeps -------------------------------------------------------------


TILES = {"0,0,0": {"tileType": {"_id": "straight"}}, "1,1,0": {"tileType": {"_id": "straight"}}}


def good(tile="0,0,0", type_="marker_in_tunnel", n=0, **extra):
    return {"id": f"{type_}@{tile}#{n}", "type": type_, "tile": tile, **extra}


@pytest.mark.parametrize(
    "entry",
    [
        "not a dict",
        good(tile="9,0,0"),  # outside a 3 x 3 x 1 map
        good(tile="0,0,2"),
        good(edge="up"),
        {**good(), "id": 7},
    ],
    ids=["shape", "x", "floor", "edge", "id"],
)
def test_the_editor_save_drops_an_element_that_does_not_fit(entry):
    kept = normalize_line_map_definition(
        {
            "width": 3,
            "length": 3,
            "height": 1,
            "tiles": TILES,
            "elements": [entry, good(tile="1,1,0")],
        }
    )["elements"]
    assert kept == [good(tile="1,1,0")]


def test_a_line_element_goes_with_its_deleted_tile():
    kept = normalize_line_map_definition(
        {"width": 3, "length": 3, "tiles": TILES, "elements": [good(tile="2,2,0"), good()]}
    )["elements"]
    assert kept == [good()]


def test_the_editor_save_keeps_each_id_once_and_does_not_ask_the_rules_about_the_type():
    kept = normalize_line_map_definition(
        {
            "width": 3,
            "length": 3,
            "tiles": TILES,
            "elements": [good(type_="never_heard_of_it"), good(type_="never_heard_of_it")],
        }
    )["elements"]
    assert kept == [good(type_="never_heard_of_it")]


def test_maze_elements_sit_on_tile_places_only():
    definition = {**_cms_maze_map_definition(), "elements": [good("1,1,0"), good("2,1,0")]}
    assert normalize_maze_map_definition(definition)["elements"] == [good("1,1,0")]


# --- the map checks ----------------------------------------------------------------------------


def maze_map(*, middle_wall, start=True):
    """Two tiles side by side in an outer wall; the wall between them closes the second off."""
    walls = ["0,1,0", "4,1,0", "1,0,0", "3,0,0", "1,2,0", "3,2,0"] + (
        ["2,1,0"] if middle_wall else []
    )
    return normalize_maze_map_definition(
        {
            "width": 2,
            "length": 1,
            "startTile": {"x": 1, "y": 1, "z": 0} if start else {"x": 0, "y": 0, "z": 0},
            "cells": {key: {"isWall": True} for key in walls},
        }
    )


def problems(definition, graph, kind, change=lambda layout: None):
    layout = starter(graph)
    change(layout)
    return {p.code: p for p in check_map(definition, layout, graph, kind)}


def test_a_maze_tile_the_walls_cut_off_is_a_must_fix_that_names_it():
    found = problems(maze_map(middle_wall=True), MAZE_GRAPH, "maze")
    assert (found["unreachable"].level, found["unreachable"].tile) == ("must", "3,1,0")
    assert "unreachable" not in problems(maze_map(middle_wall=False), MAZE_GRAPH, "maze")


def test_a_maze_with_no_start_tile_says_linear_and_floating_cannot_be_worked_out():
    found = problems(maze_map(middle_wall=False, start=False), MAZE_GRAPH, "maze")
    assert found["no-start"].level == "must"
    assert "linear and floating" in found["no-start"].message


def test_an_element_of_a_type_the_rules_do_not_have_is_a_must_fix():
    definition = normalize_line_map_definition(
        {"width": 3, "length": 3, "tiles": TILES, "elements": [good(type_="marker_gone")]}
    )
    found = problems(definition, LINE_GRAPH, "line")["unknown-type"]
    assert (found.level, found.element, found.tile) == ("must", "marker_gone@0,0,0#0", "0,0,0")


def test_a_maze_victim_marker_without_an_element_type_is_a_must_fix():
    def drop_phi(layout):
        layout["element_types"] = [t for t in layout["element_types"] if t["id"] != "phi"]

    found = problems(
        normalize_maze_map_definition(_cms_maze_map_definition()), MAZE_GRAPH, "maze", drop_phi
    )
    assert (found["unknown-victim"].level, found["unknown-victim"].tile) == ("must", "3,1,0")


def test_placed_elements_whose_input_left_the_rules_are_a_note():
    def feed_a_removed_input(layout):
        layout["element_types"].append(
            {
                **layout_model.element_types(layout)["ramp"],
                "id": "old",
                "name": "Old",
                "store": {"kind": "element"},
                "scored_by": {"input": "in_gone"},
            }
        )

    definition = normalize_line_map_definition(
        {"width": 3, "length": 3, "tiles": TILES, "elements": [good(type_="old")]}
    )
    found = problems(definition, LINE_GRAPH, "line", feed_a_removed_input)["input-removed"]
    assert (found.level, found.element) == ("note", "old@0,0,0#0")


def test_the_one_rules_line_counts_the_inputs_not_set_up_yet():
    b = GraphBuilder("line", "Mine")
    b.add("in_extra", "count", "Extra")
    layout = starter(b.graph)
    del layout["inputs"]["in_extra"]
    found = {
        p.code: p
        for p in check_map({"width": 1, "length": 1, "height": 1}, layout, b.graph, "line")
    }
    assert found["rules-todo"].message == "Judge screen: 1 input is not set up yet."
    assert found["rules-todo"].level == "todo"


@pytest.mark.parametrize(
    ("live", "dead", "level"), [(0, 0, "todo"), (2, 1, "note")], ids=["none", "some"]
)
def test_a_line_map_says_how_many_victims_the_judge_can_add(live, dead, level):
    definition = normalize_line_map_definition(
        {"width": 3, "length": 3, "victims": {"live": live, "dead": dead}}
    )
    found = problems(definition, LINE_GRAPH, "line")
    assert [p.level for code, p in found.items() if code in ("no-victims", "victims")] == [level]


# --- what the judge taps ----------------------------------------------------------------------


def outer_walled_maze(victim_tile):
    """A 5 x 5 maze (the border is implicit) with the start in a corner: the ring is linear, the
    middle tile (5, 5) floats."""
    cells = {victim_tile: {"tile": {"victims": {"top": "phi"}}}}
    return normalize_maze_map_definition(
        {"width": 5, "length": 5, "startTile": {"x": 1, "y": 1, "z": 0}, "cells": cells}
    )


@pytest.mark.parametrize(
    ("victim_tile", "tile_kind", "points", "other_points"),
    [("9,1,0", "Linear", 15, 25), ("5,5,0", "Floating", 25, 15)],
    ids=["linear", "floating"],
)
def test_a_victim_pays_by_the_tile_type_the_walls_give_it(
    victim_tile, tile_kind, points, other_points
):
    taps = judge_taps(outer_walled_maze(victim_tile), starter(MAZE_GRAPH), MAZE_GRAPH, "maze")
    (row,) = taps["victims"]
    assert (row["name"], row["tile_kind"], row["points"], row["other_points"]) == (
        "PHI victim",
        tile_kind,
        points,
        other_points,
    )


def test_nothing_is_shown_for_a_victim_the_graph_cannot_score_and_checkpoints_are_counted():
    definition = normalize_maze_map_definition(_cms_maze_map_definition())
    layout = starter(MAZE_GRAPH)
    taps = judge_taps(definition, layout, MAZE_GRAPH, "maze")
    assert {t["id"]: t["count"] for t in taps["types"]}["checkpoint"] == 1
    without_victims = {
        **MAZE_GRAPH,
        "nodes": [n for n in MAZE_GRAPH["nodes"] if n["id"] != "in_victims"],
    }
    unsure = judge_taps(definition, layout, without_victims, "maze")
    assert [r["points"] for r in unsure["victims"]] == [None]


# --- the editor page ----------------------------------------------------------------------------


def palette(resp):
    return {t["id"]: t for t in resp.context["element_types"]}


def test_a_rule_set_that_gains_a_ticks_input_gains_a_placeable_type_and_a_map_keeps_it(client):
    stage = _run_stage()
    map_ = RescueMapFactory(stage=stage, width=5, length=6)
    url = _map_editor_url(stage.league.tournament, stage.league, stage, map_)
    host_client(client, stage.league.tournament)
    assert "marker_in_tunnel" not in palette(client.get(url))

    rule_set = rule_set_for(stage)
    rule_set.definition["nodes"].append(new_node("ticks", "in_tunnel", label="Tunnel"))
    rule_set.save()
    tunnel = palette(client.get(url))["marker_in_tunnel"]
    assert (tunnel["name"], tunnel["store"]) == ("Tunnel", {"kind": "element"})

    saved = _cms_map_definition(elements=[good("0,0,0")])
    form = {
        "name": saved["name"],
        "width": saved["width"],
        "length": saved["length"],
        "height": saved["height"],
        "duration_seconds": saved["duration"],
        "live_victims": 3,
        "dead_victims": 2,
        "definition_json": json.dumps(saved),
    }
    assert client.post(url, form).status_code in (302, 303)
    map_.refresh_from_db()
    assert {
        "id": "marker_in_tunnel@0,0,0#0",
        "type": "marker_in_tunnel",
        "tile": [0, 0, 0],
        "attrs": {},
    } in map_.definition["elements"]
    placed = client.get(url).context["cards"]["taps"]["types"]
    assert {t["id"]: t["count"] for t in placed}["marker_in_tunnel"] == 1


def test_the_palette_is_the_stage_rule_sets_and_graphics_types_are_left_out(client):
    line, maze = _run_stage(), _maze_stage()
    line_map = RescueMapFactory(stage=line)
    maze_map_ = RescueMapFactory(stage=maze)
    ids = {}
    for name, stage, map_ in (("line", line, line_map), ("maze", maze, maze_map_)):
        host_client(client, stage.league.tournament)
        ids[name] = set(
            palette(client.get(_map_editor_url(stage.league.tournament, stage.league, stage, map_)))
        )
    assert "phi" in ids["maze"] and "phi" not in ids["line"]
    assert not ids["line"] & {"gap", "intersection", "seesaw"}


def test_a_stage_whose_rules_cannot_score_gets_the_standard_palette_and_a_sentence(client):
    stage = _run_stage()
    map_ = RescueMapFactory(stage=stage)
    rule_set = rule_set_for(stage)
    rule_set.definition = GraphBuilder("line", "Empty").graph  # nothing links to the score
    rule_set.save()
    host_client(client, stage.league.tournament)
    resp = client.get(_map_editor_url(stage.league.tournament, stage.league, stage, map_))
    # the standard Line set, linked to nothing; gap, intersection and seesaw come from the tiles
    assert set(palette(resp)) == {"speedbump", "ramp", "obstacle", "checkpoint"}
    assert all(not t["scored_by"] for t in palette(resp).values())
    assert "can't score yet" in resp.context["element_types_why_not"]


def test_saving_a_maze_map_stores_the_computed_isLinear_and_the_elements(client):
    stage = _maze_stage()
    map_ = RescueMapFactory(stage=stage, width=2, length=2)
    host_client(client, stage.league.tournament)
    definition = _cms_maze_map_definition(elements=[good("3,3,0")])
    definition["cells"]["3,3,0"]["tile"]["isLinear"] = "nonsense"  # the client's word never counts
    url = _map_editor_url(stage.league.tournament, stage.league, stage, map_)
    assert client.post(url, _editor_post_data(definition)).status_code in (302, 303)
    stored = RescueMap.objects.get(pk=map_.pk).definition
    assert any(e["id"] == "marker_in_tunnel@3,3,0#0" for e in stored["elements"])
    assert "isLinear" not in json.dumps(stored)  # computed on demand, never stored
    editor = legacy_editor.editor_definition(RescueMap.objects.get(pk=map_.pk))
    assert all(isinstance(c["isLinear"], bool) for c in editor["cells"].values() if c.get("isTile"))


def test_a_locked_map_shows_the_alert_and_can_still_be_duplicated(client):
    stage = _run_stage()
    map_ = RescueMapFactory(
        stage=stage, definition=_cms_map_definition(name="Played"), name="Played", width=5, length=6
    )
    RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.SCORED)
    host_client(client, stage.league.tournament)
    url = _map_editor_url(stage.league.tournament, stage.league, stage, map_)
    assert client.get(url).context["locked"] is True
    assert client.post(url, {"action": "duplicate", "name": "Changed"}).status_code in (302, 303)
    copy_ = RescueMap.objects.exclude(pk=map_.pk).get(stage=stage)
    assert copy_.name == "Played copy"
    assert copy_.definition == map_.definition


def test_the_cards_are_answered_for_the_map_on_screen_and_store_nothing(client):
    stage = _run_stage()
    map_ = RescueMapFactory(stage=stage, width=3, length=3)
    host_client(client, stage.league.tournament)
    on_screen = {
        "width": 3,
        "length": 3,
        "height": 1,
        "tiles": TILES,
        "elements": [good(type_="marker_gone")],
    }
    resp = client.post(
        _map_editor_url(stage.league.tournament, stage.league, stage, map_),
        {"action": "elements_preview", "definition_json": json.dumps(on_screen)},
    )
    assert b"marker_gone@0,0,0#0" in resp.content
    map_.refresh_from_db()
    assert not map_.definition
