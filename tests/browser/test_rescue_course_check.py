"""Checking a built Rescue course is a local interaction with the saved map."""

from playwright.sync_api import expect

from rescue.tests.factories import RescueMapFactory
from rescue.tests.maze_map_editor_helpers import _maze_stage
from rescue.tests.views_helpers import _cms_maze_map_definition, _maps_url, _run_stage


def open_check(page, stage, definition):
    course = RescueMapFactory(stage=stage, definition=definition)
    page.goto(_maps_url(stage.league.tournament, stage.league, stage))
    page.get_by_role("link", name="Check course").click()
    return course


def test_line_check_covers_placed_tiles_across_floors(host_page, smoke):
    """Drive a multi-floor check, reload it and then open a changed map in a real browser."""
    page = host_page
    definition = {
        "height": 2,
        "tiles": {
            "0,0,0": {"tileType": {"_id": "straight", "image": "tile-0.png"}},
            "1,0,1": {"tileType": {"_id": "corner", "image": "tile-0.png"}},
        },
    }
    course = open_check(page, _run_stage(smoke.tournament), definition)
    tiles = page.locator("[data-check-tile]")
    expect(tiles).to_have_count(1)
    tiles.first.click()
    page.get_by_role("button", name="Floor 1").click()
    page.get_by_role("button", name="Flag", exact=True).click()
    tiles.first.press("Enter")
    page.reload()
    page.locator("[data-check-flags] button").click()
    expect(tiles.first).to_be_focused()
    expect(tiles.first).to_have_attribute("data-mark", "flagged")
    tiles.first.click()
    expect(page.locator("progress")).to_have_js_property("value", 2)
    stored = course.definition
    course.refresh_from_db()
    assert course.definition == stored
    course.save()
    page.reload()
    expect(page.locator("progress")).to_have_js_property("value", 0)


def test_maze_check_keeps_walls_fixed(host_page, smoke):
    """The Maze grid is drawn in JavaScript: tiles are buttons, walls are not."""
    page = host_page
    open_check(page, _maze_stage(smoke.tournament), _cms_maze_map_definition())
    walls = page.locator(".maze-edge.is-wall:not(.is-border)")
    before = walls.count()
    assert before
    walls.first.click()
    expect(walls).to_have_count(before)
    tiles = page.locator("[data-check-tile]")
    expect(tiles).to_have_count(4)
    tiles.first.click()
    tiles.first.click()
    expect(tiles.first).to_have_attribute("data-mark", "unchecked")
