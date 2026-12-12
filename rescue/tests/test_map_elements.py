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
from rescue.models import RescueMap, RescueRun
from rescue.rules import library
from rescue.rules.layout import model as layout_model
from rescue.rules.layout.starter import starter
from rescue.rules.service import rule_set_for
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.graph_builder import GraphBuilder, new_node
from rescue.tests.rules_helpers import host_client
from rescue.tests.views_helpers import (
    _cms_map_definition,
    _map_editor_url,
    _run_stage,
)

pytestmark = pytest.mark.django_db


def normalize_line_map_definition(data):
    """What the old editor makes of ``data``: its JSON as the map document keeps it."""
    return legacy_editor.to_editor(legacy_editor.from_editor(data, None))


CASES = json.loads(
    (Path(__file__).parent / "fixtures/map_elements.json").read_text(encoding="utf-8")
)["cases"]
BUNDLED = {
    e["name"]: e["definition"]
    for e in json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
}
LINE_GRAPH = BUNDLED["Rescue Line 2026"]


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


# --- the map checks ----------------------------------------------------------------------------


def problems(definition, graph, change=lambda layout: None):
    layout = starter(graph)
    change(layout)
    return {p.code: p for p in check_map(definition, layout, graph)}


def test_an_element_of_a_type_the_rules_do_not_have_is_a_must_fix():
    definition = normalize_line_map_definition(
        {"width": 3, "length": 3, "tiles": TILES, "elements": [good(type_="marker_gone")]}
    )
    found = problems(definition, LINE_GRAPH)["unknown-type"]
    assert (found.level, found.element, found.tile) == ("must", "marker_gone@0,0,0#0", "0,0,0")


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
    found = problems(definition, LINE_GRAPH, feed_a_removed_input)["input-removed"]
    assert (found.level, found.element) == ("note", "old@0,0,0#0")


def test_the_one_rules_line_counts_the_inputs_not_set_up_yet():
    b = GraphBuilder("line", "Mine")
    b.add("in_extra", "count", "Extra")
    layout = starter(b.graph)
    del layout["inputs"]["in_extra"]
    found = {p.code: p for p in check_map({"width": 1, "length": 1, "height": 1}, layout, b.graph)}
    assert found["rules-todo"].message == "Judge screen: 1 input is not set up yet."
    assert found["rules-todo"].level == "todo"


@pytest.mark.parametrize(
    ("live", "dead", "level"), [(0, 0, "todo"), (2, 1, "note")], ids=["none", "some"]
)
def test_a_line_map_says_how_many_victims_the_judge_can_add(live, dead, level):
    definition = normalize_line_map_definition(
        {"width": 3, "length": 3, "victims": {"live": live, "dead": dead}}
    )
    found = problems(definition, LINE_GRAPH)
    assert [p.level for code, p in found.items() if code in ("no-victims", "victims")] == [level]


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


def test_the_line_palette_leaves_the_tile_picture_types_out(client):
    stage = _run_stage()
    host_client(client, stage.league.tournament)
    resp = client.get(
        _map_editor_url(stage.league.tournament, stage.league, stage, RescueMapFactory(stage=stage))
    )
    assert not set(palette(resp)) & {"gap", "intersection", "seesaw"}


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
