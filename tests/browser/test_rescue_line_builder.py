"""The Line page of the editor core, in a real browser: the tile layer (place, turn, mirror), the route
by edge points with its numbered badges, the neighbour check in the Checks card, and the walls that
close the evacuation zone (tinted) an entrance opens. The rules are ``rescue/tests/test_line_placement.py``'s,
``test_line_route.py``'s and ``test_line_neighbours.py``'s; here the mouse and keys do the editing."""

from playwright.sync_api import expect

from rescue.maps import format as map_format
from rescue.maps.tile_library import palette, stage_tiles
from rescue.models import RescueMap, RescueTileDesign
from rescue.tests.factories import RescueMapFactory
from rescue.tests.line_map_helpers import drawn, library_designs, line_doc
from rescue.tests.views_helpers import _run_stage
from tests.browser.map_builder import click, doc, drag, open_editor, tool, walls

from .conftest import open_picklist


def line(host_page, smoke):
    stage = _run_stage(smoke.tournament)
    designs = library_designs(stage)
    map_ = RescueMapFactory(
        stage=stage, definition=map_format.empty("line", width=4, length=3), width=4, length=3
    )
    open_editor(host_page, stage, map_)
    return host_page, {k: palette.key_of(d) for k, d in designs.items()}


def pick(page, design):
    tool(page, "tile")
    page.locator(f'[data-design="{design}"]').click()


def start_at(page, x, y):
    tool(page, "select")
    click(page, x + 0.5, y + 0.5)
    page.locator("[data-set-start]").click()


def test_the_tile_tool_places_a_design_and_a_second_click_turns_it(host_page, smoke):
    page, ids = line(host_page, smoke)
    pick(page, ids["straight"])
    click(page, 0.5, 0.5)
    assert [(t["x"], t["y"], t["rotation"]) for t in doc(page)["tiles"]] == [(0, 0, 0)]
    assert ids["straight"] in doc(page)["tile_set"]["designs"]  # the map embeds the design
    click(page, 0.5, 0.5)
    assert doc(page)["tiles"][0]["rotation"] == 90


def test_the_label_filter_starts_on_the_stages_label_and_the_ticked_labels_pick_the_tiles(
    host_page, smoke
):
    page, ids = line(host_page, smoke)
    stage = RescueMap.objects.get().stage
    start = stage_tiles.stage_label(stage)
    RescueTileDesign.objects.create(
        stage=stage,
        name="Seesaw",
        kind="drawing",
        shapes=drawn({"west": "east"}),
        labels=["Extras"],
    )
    page.reload()
    page.wait_for_selector(".med-svg")
    tool(page, "tile")
    chips = page.locator("[data-palette-designs] button[data-design]")
    expect(chips).to_have_count(len(ids))  # the stage's label: its loaded tiles, not Seesaw
    pop = open_picklist(page, 'input[name="tile_labels"]')
    pop.get_by_label("Extras", exact=True).check()
    expect(chips).to_have_count(len(ids) + 1)
    pop.get_by_label(start, exact=True).uncheck()
    expect(chips).to_have_count(1)
    assert doc(page)["tile_set"]["id"] == ""  # the filter is not part of the map


def test_removing_a_floor_with_placed_tiles_asks_and_the_tiles_go_with_it(host_page, smoke):
    page, ids = line(host_page, smoke)
    page.locator("[data-floors-add]").click()
    page.locator('[data-floor="1"]').click()
    pick(page, ids["straight"])
    click(page, 0.5, 0.5)
    page.locator("[data-floors-remove]").click()
    expect(page.locator("[data-floors-ask]")).to_contain_text("1 placed tile")
    page.locator("button[data-floors-confirm]").click()
    assert doc(page)["size"]["floors"] == 1
    assert doc(page)["tiles"] == []


def test_the_side_panel_is_fixed_in_its_column_and_scrolls_inside_itself(host_page, smoke):
    page, _ = line(host_page, smoke)
    panel = "() => document.querySelector('.med-left').getBoundingClientRect().height"
    stage = "() => document.querySelector('.med-stage').getBoundingClientRect().height"
    assert page.evaluate(panel) == page.evaluate(stage)
    assert (
        page.evaluate("getComputedStyle(document.querySelector('.med-left')).position") != "sticky"
    )


def test_r_turns_and_m_mirrors_the_selected_tile(host_page, smoke):
    page, ids = line(host_page, smoke)
    pick(page, ids["corner"])
    click(page, 1.5, 1.5)
    tool(page, "select")
    click(page, 1.5, 1.5)
    page.keyboard.press("r")
    page.keyboard.press("m")
    tile = doc(page)["tiles"][0]
    assert (tile["rotation"], tile["mirror"]) == (90, True)


def test_the_route_is_numbered_on_the_tiles_from_the_start_tile(host_page, smoke):
    page, ids = line(host_page, smoke)
    pick(page, ids["straight"])
    click(page, 0.5, 0.5)
    click(page, 1.5, 0.5)
    start_at(page, 0, 0)
    expect(page.locator(".med-badge")).to_have_count(2)
    expect(page.locator("[data-line-route] .line-passage")).to_have_count(2)


def test_tiles_whose_line_points_do_not_meet_are_a_problem_in_the_checks(host_page, smoke):
    page, ids = line(host_page, smoke)
    pick(page, ids["straight"])
    click(page, 0.5, 0.5)
    click(page, 1.5, 0.5)
    tool(page, "select")
    click(page, 1.5, 0.5)
    page.keyboard.press(
        "r"
    )  # the second tile now leaves by north and south: nothing meets the first
    expect(page.locator(".med-mismatch")).to_have_count(1)
    expect(page.locator("[data-elements-cards]").get_by_text("don't meet")).to_be_visible()


def test_walls_go_on_any_edge_and_close_the_zone_the_entrance_opens(host_page, smoke):
    stage = _run_stage(smoke.tournament)
    rows = [". . . .", ". . . .", ". . . ."]
    start = line_doc(
        rows, {(2, 2): {"zone_entrance": "east"}}
    )  # no walls yet: the zone leaks everywhere
    map_ = RescueMapFactory(stage=stage, definition=start, width=4, length=3)
    page = host_page
    open_editor(page, stage, map_)
    expect(page.locator(".med-zone")).to_have_count(12)
    tool(page, "wall")
    drag(page, (3, 2), (4, 2))  # the north edge of the corner cell, with no tile anywhere
    assert walls(page) == [(3, 2, 0, "north")]
    expect(page.locator(".med-zone")).to_have_count(1)  # the cell is closed: the tint follows
