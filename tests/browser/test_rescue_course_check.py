"""Checking a built Rescue course: ticks are saved on the server and Mark ready follows the last one."""

import re

from playwright.sync_api import expect

from rescue.maps import format as map_format
from rescue.tests.factories import RescueMapFactory
from rescue.tests.maze_map_editor_helpers import _maze_stage, maze_document
from rescue.tests.views_helpers import _cms_maze_map_definition, _maps_url, _run_stage


def open_check(page, stage, definition, **fields):
    course = RescueMapFactory(stage=stage, definition=definition, **fields)
    page.goto(_maps_url(stage.league.tournament, stage.league, stage))
    page.get_by_role("link", name="Check course").click()
    return course


def two_floor_line_map():
    """A Line map document with one placed tile on each of two floors (and an empty square beside)."""
    design = {"image": "tile-0.png", "paths": {"west": "east", "east": "west"}}
    return map_format.read(
        {
            "format": map_format.FORMAT,
            "version": map_format.VERSION,
            "league": "line",
            "size": {"width": 2, "length": 1, "floors": 2},
            "start": {"x": 0, "y": 0, "z": 0},
            "tile_set": {"id": "", "designs": {"straight": design}},
            "tiles": [
                {"x": 0, "y": 0, "z": 0, "design": "straight"},
                {"x": 1, "y": 0, "z": 1, "design": "straight", "rotation": 90},
            ],
        }
    )


def test_line_check_covers_placed_tiles_across_floors(host_page, smoke):
    """Drive a multi-floor check in a real browser: the ticks are saved and come back after a reload."""
    page = host_page
    document = two_floor_line_map()
    course = open_check(page, _run_stage(smoke.tournament), document, width=2, length=1, height=2)
    expect(page.locator(".maze-tile")).to_have_count(2)  # the empty square is drawn, not checked
    tiles = page.locator("[data-check-tile]")
    expect(tiles).to_have_count(1)
    expect(tiles.first.locator("img.line-design")).to_be_visible()
    tiles.first.click()
    expect(tiles.first).to_have_attribute("data-mark", "ticked")
    page.get_by_role("button", name="Floor 1").click()
    expect(tiles.first.locator("img.line-design")).to_have_attribute("style", re.compile("rotate"))
    tiles.first.press("Enter")
    expect(page.locator("progress")).to_have_js_property("value", 2)
    page.wait_for_load_state("networkidle")  # the saves have been answered
    page.reload()
    expect(page.locator("progress")).to_have_js_property("value", 2)
    expect(tiles.first).to_have_attribute("title", re.compile("ticked by"))
    stored = course.definition
    course.refresh_from_db()
    assert course.definition == stored
    assert len(course.course_check) == 2


def test_maze_check_keeps_walls_fixed(host_page, smoke):
    """The Maze grid is drawn in JavaScript: tiles are buttons, walls are not."""
    page = host_page
    open_check(page, _maze_stage(smoke.tournament), _cms_maze_map_definition())
    walls = page.locator(".maze-edge.is-wall:not(.is-border)")
    expect(
        walls.first
    ).to_be_visible()  # the grid is drawn on DOMContentLoaded; count() does not wait
    before = walls.count()
    assert before
    walls.first.click()
    expect(walls).to_have_count(before)
    tiles = page.locator("[data-check-tile]")
    expect(tiles).to_have_count(4)
    tiles.first.click()
    tiles.first.click()
    expect(tiles.first).to_have_attribute("data-mark", "unchecked")


def test_mark_ready_is_offered_only_when_every_tile_is_ticked(host_page, smoke):
    page = host_page
    open_check(page, _maze_stage(smoke.tournament), maze_document())
    tiles = page.locator("[data-check-tile]")
    ready = page.get_by_role("button", name="Mark ready")
    expect(tiles).to_have_count(3)
    for n in range(2):
        tiles.nth(n).click()
    expect(ready).to_be_hidden()
    tiles.nth(2).click()
    expect(ready).to_be_visible()
    tiles.nth(2).click()
    expect(ready).to_be_hidden()
    tiles.nth(2).click()
    page.wait_for_load_state("networkidle")  # the saves have been answered
    page.reload()
    expect(page.locator("[data-mark=ticked]")).to_have_count(3)
    ready.click()
    expect(page.get_by_role("button", name="Back to draft")).to_be_visible()
