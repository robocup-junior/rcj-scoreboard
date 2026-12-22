"""The Line page of the editor core, in a real browser: the tile layer (place, turn, mirror), the route
by edge points with its numbered badges, the neighbour check in the Checks card, and the walls that
close the evacuation zone (tinted) an entrance opens. The rules are ``rescue/tests/test_line_placement.py``'s,
``test_line_route.py``'s and ``test_line_neighbours.py``'s; here the mouse and keys do the editing."""

from playwright.sync_api import expect

from rescue.maps.tile_library import palette, stage_tiles
from rescue.models import RescueTileDesign
from rescue.tests.factories import RescueMapFactory
from rescue.tests.line_map_helpers import drawn, library_designs, line_doc
from rescue.tests.views_helpers import _run_stage
from tests.browser.map_builder import click, doc, drag, open_editor, tool, walls

from .conftest import open_picklist


def line(host_page, smoke):
    """A 4 x 3 Line map: no tiles, an evacuation zone entrance on the east edge of cell (2, 2) and no
    wall yet (the zone leaks everywhere); the stage has a tile design ("Seesaw") of its own label."""
    stage = _run_stage(smoke.tournament)
    designs = library_designs(stage)
    RescueTileDesign.objects.create(
        stage=stage,
        name="Seesaw",
        kind="drawing",
        shapes=drawn({"west": "east"}),
        labels=["Extras"],
    )
    start = line_doc([". . . .", ". . . .", ". . . ."], {(2, 2): {"zone_entrance": "east"}})
    map_ = RescueMapFactory(stage=stage, definition=start, width=4, length=3)
    open_editor(host_page, stage, map_)
    return host_page, {k: palette.key_of(d) for k, d in designs.items()}, stage


def pick(page, design):
    tool(page, "tile")
    page.locator(f'[data-design="{design}"]').click()


def start_at(page, x, y):
    tool(page, "select")
    click(page, x + 0.5, y + 0.5)
    page.locator("[data-set-start]").click()


def test_the_line_page_places_tiles_numbers_the_route_checks_neighbours_and_closes_the_zone(
    host_page, smoke
):
    page, ids, stage = line(host_page, smoke)
    # stage: walls go on any edge and close the zone the entrance opens
    expect(page.locator(".med-zone")).to_have_count(12)
    tool(page, "wall")
    drag(page, (3, 2), (4, 2))  # the north edge of the corner cell, with no tile anywhere
    assert walls(page) == [(3, 2, 0, "north")]
    expect(page.locator(".med-zone")).to_have_count(1)  # the cell is closed: the tint follows
    # stage: the side panel is fixed in its column and scrolls inside itself
    panel = "() => document.querySelector('.med-left').getBoundingClientRect().height"
    stage_height = "() => document.querySelector('.med-stage').getBoundingClientRect().height"
    assert page.evaluate(panel) == page.evaluate(stage_height)
    assert (
        page.evaluate("getComputedStyle(document.querySelector('.med-left')).position") != "sticky"
    )
    # stage: the tile tool places a design and a second click turns it
    pick(page, ids["straight"])
    click(page, 0.5, 0.5)
    assert [(t["x"], t["y"], t["rotation"]) for t in doc(page)["tiles"]] == [(0, 0, 0)]
    assert ids["straight"] in doc(page)["tile_set"]["designs"]  # the map embeds the design
    click(page, 0.5, 0.5)
    assert doc(page)["tiles"][0]["rotation"] == 90
    for _ in range(3):
        click(page, 0.5, 0.5)  # round to 0 again: the route can run along it
    assert doc(page)["tiles"][0]["rotation"] == 0
    # stage: the route is numbered on the tiles from the start tile
    click(page, 1.5, 0.5)
    start_at(page, 0, 0)
    expect(page.locator(".med-badge")).to_have_count(2)
    expect(page.locator("[data-line-route] .line-passage")).to_have_count(2)
    # stage: tiles whose line points do not meet are a problem in the checks
    tool(page, "select")
    click(page, 1.5, 0.5)
    page.keyboard.press("r")  # the second tile now leaves by north and south: nothing meets
    expect(page.locator(".med-mismatch")).to_have_count(1)
    expect(page.locator("[data-elements-cards]").get_by_text("don't meet")).to_be_visible()
    # stage: r turns and m mirrors the selected tile
    pick(page, ids["corner"])
    click(page, 2.5, 1.5)
    tool(page, "select")
    click(page, 2.5, 1.5)
    page.keyboard.press("r")
    page.keyboard.press("m")
    tile = next(t for t in doc(page)["tiles"] if (t["x"], t["y"]) == (2, 1))
    assert (tile["rotation"], tile["mirror"]) == (90, True)
    # stage: removing a floor with placed tiles asks and the tiles go with it
    tiles_before = len(doc(page)["tiles"])
    page.locator("[data-floors-add]").click()
    page.locator('[data-floor="1"]').click()
    pick(page, ids["straight"])
    click(page, 0.5, 0.5)
    assert len(doc(page)["tiles"]) == tiles_before + 1
    page.locator("[data-floors-remove]").click()
    expect(page.locator("[data-floors-ask]")).to_contain_text("1 placed tile")
    page.locator("button[data-floors-confirm]").click()
    assert doc(page)["size"]["floors"] == 1
    assert len(doc(page)["tiles"]) == tiles_before
    # stage: the label filter starts on the stage's label and the ticked labels pick the tiles
    label = stage_tiles.stage_label(stage)
    tool(page, "tile")
    chips = page.locator("[data-palette-designs] button[data-design]")
    expect(chips).to_have_count(len(ids))  # the stage's label: its loaded tiles, not Seesaw
    pop = open_picklist(page, 'input[name="tile_labels"]')
    pop.get_by_label("Extras", exact=True).check()
    expect(chips).to_have_count(len(ids) + 1)
    pop.get_by_label(label, exact=True).uncheck()
    expect(chips).to_have_count(1)
    assert doc(page)["tile_set"]["id"] == ""  # the filter is not part of the map
