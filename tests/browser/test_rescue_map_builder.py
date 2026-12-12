"""The map builder's Elements mode in a real browser: what only JavaScript, focus and layout show.

The rules of placing are ``rescue/tests/test_map_elements.py``'s (the browser's port answers the same
cases here); which types the palette holds is the stage's rule set, checked there too.
"""

import json
import re
from pathlib import Path

from playwright.sync_api import expect

from rescue.models import RescueMap, RescueRun
from rescue.rules.service import rule_set_for
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.graph_builder import new_node
from rescue.tests.maze_map_editor_helpers import _maze_stage
from rescue.tests.views_helpers import _cms_maze_map_definition, _map_editor_url, _run_stage

CASES = json.loads(
    (Path(__file__).parents[2] / "rescue/tests/fixtures/map_elements.json").read_text("utf-8")
)["cases"]

# Runs every fixture case with the browser's port and returns the names of the ones that answer
# differently from what the fixture (and so the server) says.
DIFFERENT_CASES = """
(cases) => {
  const P = window.RCJMapPlacement;
  const canon = (v) => JSON.stringify(v, (k, x) => (x && typeof x === 'object' && !Array.isArray(x)
    ? Object.fromEntries(Object.keys(x).sort().map((key) => [key, x[key]])) : x));
  return cases.filter((c) => {
    const definition = JSON.parse(JSON.stringify(c.definition));
    try {
      P[c.op](definition, c.kind, c.type, c.tile, c.edge);
    } catch (error) {
      return !(error instanceof P.PlacementError) || error.message !== c.expect.error;
    }
    return 'error' in c.expect || canon(P.placements(definition, c.kind, c.type)) !== canon(c.expect.placements);
  }).map((c) => c.name);
}
"""

LINE_MAP = {
    "width": 3,
    "length": 2,
    "height": 1,
    "tiles": {"0,0,0": {"tileType": "straight"}, "1,0,0": {"tileType": "corner"}},
}


def open_editor(page, stage, map_):
    page.goto(_map_editor_url(stage.league.tournament, stage.league, stage, map_))


def line_editor(page, stage, **extra):
    map_ = RescueMapFactory(stage=stage, width=3, length=2, definition=LINE_MAP, **extra)
    open_editor(page, stage, map_)
    return map_


def cell(page, x, y):
    return page.locator(f'[data-x="{x}"][data-y="{y}"]')


def elements_mode(page):
    page.get_by_role("button", name="Elements", exact=True).click()


def chip(page, name):
    return page.locator("[data-elements-palette] button").filter(has_text=name)


def test_the_browsers_placing_answers_the_servers_on_every_fixture_case(host_page, live_server):
    page = host_page
    page.goto(live_server.url + "/")
    page.add_script_tag(url=f"{live_server.url}/static/js/rescue_map_placement.js")
    assert len(CASES) >= 30
    assert page.evaluate(DIFFERENT_CASES, CASES) == []


def test_arm_a_ramp_place_it_and_take_it_off_again_on_a_line_map(host_page, smoke):
    page = host_page
    line_editor(page, _run_stage(smoke.tournament))
    cards = page.locator("[data-elements-cards]")
    expect(page.locator("[data-elements-panel]")).to_be_hidden()
    elements_mode(page)
    expect(page.locator("[data-elements-panel]")).to_be_visible()
    expect(page.get_by_text("not built yet")).to_be_visible()  # where the types are set

    chip(page, "Ramp").click()
    cell(page, 0, 0).click()
    expect(cell(page, 0, 0).locator(".map-editor-badge.ramp")).to_be_visible()
    expect(chip(page, "Ramp").locator(".count")).to_have_text("1")
    expect(cards.locator("li").filter(has_text="Ramp").locator("strong")).to_have_text("1")

    cell(page, 0, 0).click()  # the same tile again takes it off
    expect(page.locator(".map-editor-badge.ramp")).to_have_count(0)
    expect(chip(page, "Ramp").locator(".count")).to_have_text("0")

    cell(page, 2, 1).click()  # no tile there: refused in words, nothing changes
    expect(page.locator("[data-elements-status]")).to_have_text("Place a tile there first.")
    expect(page.locator(".map-editor-badge.ramp")).to_have_count(0)


def test_a_marker_the_rule_set_added_is_drawn_on_its_tile_and_saved_with_the_map(host_page, smoke):
    page = host_page
    stage = _run_stage(smoke.tournament)
    rule_set = rule_set_for(stage)
    rule_set.definition["nodes"].append(new_node("ticks", "in_tunnel", label="Tunnel"))
    rule_set.save()
    map_ = line_editor(page, stage)
    elements_mode(page)
    chip(page, "Tunnel").click()
    cell(page, 1, 0).click()
    expect(cell(page, 1, 0).locator(".map-el-mark")).to_have_text("TUN")
    page.get_by_role("button", name="Save map").click()
    expect(cell(page, 1, 0).locator(".map-el-mark")).to_have_text("TUN")
    map_.refresh_from_db()
    assert [e["id"] for e in map_.definition["elements"]] == ["marker_in_tunnel@1,0,0#0"]


def test_the_keyboard_places_from_a_roving_tab_stop_and_keeps_the_focus(host_page, smoke):
    page = host_page
    line_editor(page, _run_stage(smoke.tournament))
    elements_mode(page)
    chip(page, "Ramp").click()
    expect(page.locator("[data-map-grid] [tabindex='0']")).to_have_count(1)
    cell(page, 0, 0).focus()
    page.keyboard.press("ArrowRight")
    expect(cell(page, 1, 0)).to_be_focused()
    page.keyboard.press("Enter")
    expect(cell(page, 1, 0).locator(".map-editor-badge.ramp")).to_be_visible()
    expect(cell(page, 1, 0)).to_be_focused()  # the grid was drawn again; the focus came back
    expect(cell(page, 1, 0)).to_have_attribute("aria-label", "Tile (1, 0): Ramp")
    page.keyboard.press("Delete")
    expect(page.locator(".map-editor-badge.ramp")).to_have_count(0)
    expect(cell(page, 1, 0)).to_be_focused()


def test_a_victim_goes_on_the_clicked_edge_unless_the_tile_cannot_hold_it(host_page, smoke):
    page = host_page
    stage = _maze_stage(smoke.tournament)
    map_ = RescueMapFactory(stage=stage, width=2, length=2, definition=_cms_maze_map_definition())
    open_editor(page, stage, map_)
    elements_mode(page)
    chip(page, "PHI victim").click()
    cell(page, 3, 3).click(position={"x": 24, "y": 3})
    expect(cell(page, 3, 3).locator(".maze-victim.top")).to_be_visible()
    expect(page.locator('[data-elements-cards] [data-select-tile="3,3,0"]')).to_be_visible()
    cell(page, 1, 1).click()  # the start tile is a checkpoint: a victim cannot share it
    expect(page.locator("[data-elements-status]")).to_contain_text("A victim can't share a tile")
    expect(cell(page, 1, 1).locator(".maze-victim")).to_have_count(0)


def test_the_maze_overlay_hatches_floating_tiles_and_follows_a_wall(host_page, smoke):
    """Outer walls only: the middle tile floats. A wall next to the start tile joins the wall chain."""
    page = host_page
    stage = _maze_stage(smoke.tournament)
    outer = [f"0,{y},0" for y in (1, 3, 5)] + [f"6,{y},0" for y in (1, 3, 5)]
    outer += [f"{x},0,0" for x in (1, 3, 5)] + [f"{x},6,0" for x in (1, 3, 5)]
    map_ = RescueMapFactory(
        stage=stage,
        width=3,
        length=3,
        definition={
            "width": 3,
            "length": 3,
            "startTile": {"x": 1, "y": 1, "z": 0},
            "cells": {key: {"isWall": True} for key in outer},
        },
    )
    open_editor(page, stage, map_)
    floating = page.locator(".maze-editor-tile.is-floating")
    expect(floating).to_have_count(1)
    expect(floating.locator(".maze-floating-label")).to_have_text("Floating")
    expect(page.locator("[data-maze-reachable-status]")).to_have_text(
        "8 linear \u00b7 1 floating \u00b7 0 black"
    )
    page.locator("[data-maze-grid] > button").nth(1 * 7 + 2).click()  # the wall at (2, 1)
    expect(floating).to_have_count(0)
    expect(page.locator("[data-maze-reachable-status]")).to_have_text(
        "9 linear \u00b7 0 floating \u00b7 0 black"
    )


def test_a_map_with_judged_runs_cannot_be_placed_on_and_offers_a_duplicate(host_page, smoke):
    page = host_page
    stage = _run_stage(smoke.tournament)
    map_ = line_editor(page, stage, name="Played")
    RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.SCORED)
    page.reload()
    expect(page.get_by_role("alert").filter(has_text="judged runs")).to_be_visible()
    expect(page.get_by_role("button", name="Save map")).to_be_disabled()
    elements_mode(page)
    expect(chip(page, "Ramp")).to_be_disabled()
    page.get_by_role("button", name="Duplicate map").click()
    expect(page).to_have_url(re.compile(rf"/maps/(?!{map_.pk}/)\d+/edit/$"))
    assert RescueMap.objects.filter(stage=stage, name="Played copy").exists()
