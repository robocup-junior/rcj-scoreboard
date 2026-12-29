"""The Line page of the editor core, in a real browser: the tile layer (place, turn, mirror), the route
by edge points with its numbered badges, the neighbour check in the Checks card, and the walls that
close the evacuation zone (tinted) an entrance opens. The rules are ``rescue/tests/test_line_placement.py``'s,
``test_line_route.py``'s and ``test_line_neighbours.py``'s; here the mouse and keys do the editing."""

from playwright.sync_api import expect

from rescue.maps.tile_library import palette, stage_tiles
from rescue.models import RescueTileDesign
from rescue.tests.factories import RescueMapFactory
from rescue.tests.line_map_helpers import DESIGNS, drawn, library_designs, line_doc
from rescue.tests.views_helpers import _run_stage
from tests.browser.conftest import open_picklist
from tests.browser.map_builder import click, doc, drag, open_editor, tool, walls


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
    designs["begin"] = RescueTileDesign.objects.create(
        stage=stage,
        name="Begin",
        kind="drawing",
        role="start",
        shapes=DESIGNS["begin"]["shapes"],
        labels=designs["straight"].labels,
    )
    map_ = RescueMapFactory(stage=stage, definition=start, width=4, length=3)
    open_editor(host_page, stage, map_)
    return host_page, {k: palette.key_of(d) for k, d in designs.items()}, stage


def pick(page, design):
    tool(page, "tile")
    page.locator(f'[data-design="{design}"]').click()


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
    # stage: the tile tool places a design and a second click turns it
    pick(page, ids["begin"])
    click(page, 0.5, 0.5)
    assert [(t["x"], t["y"], t["rotation"]) for t in doc(page)["tiles"]] == [(0, 0, 0)]
    assert ids["begin"] in doc(page)["tile_set"]["designs"]  # the map embeds the design
    assert doc(page)["start"] == {"x": 0, "y": 0, "z": 0}  # a start tile starts the map
    click(page, 0.5, 0.5)
    assert doc(page)["tiles"][0]["rotation"] == 90
    for _ in range(3):
        click(page, 0.5, 0.5)  # round to 0 again: the route can run along it
    assert doc(page)["tiles"][0]["rotation"] == 0
    # stage: the route is numbered on the tiles from the start tile
    pick(page, ids["straight"])
    click(page, 1.5, 0.5)
    expect(page.locator(".med-badge")).to_have_count(2)
    # stage: moving the start tile as a block takes the start along (Undo moves both back)
    page.evaluate(
        "rcjEditor.edit('move', (d) => window.RCJEditor.selection.move("
        "d, {z: 0, x0: 0, y0: 0, x1: 0, y1: 0}, 0, 1))"
    )
    assert doc(page)["start"] == {"x": 0, "y": 1, "z": 0}
    page.locator("[data-builder-undo]").click()
    assert doc(page)["start"] == {"x": 0, "y": 0, "z": 0}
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
    # stage: removing a floor moves the tiles above it down, and placed tiles are named and go with it
    ground = [t for t in doc(page)["tiles"] if t["z"] == 0]
    page.locator("[data-floors-add]").click()
    page.locator("[data-floors-add]").click()
    page.locator('[data-floor="2"]').click()
    pick(page, ids["straight"])
    click(page, 0.5, 0.5)
    page.locator('[data-floor="1"]').click()
    page.locator("[data-floors-remove]").click()  # empty: no question
    assert [t["z"] for t in doc(page)["tiles"] if t["z"]] == [1]
    page.locator('[data-floor="1"]').click()
    page.locator("[data-floors-remove]").click()
    expect(page.locator("[data-floors-ask]")).to_contain_text("1 placed tile")
    page.locator("button[data-floors-confirm]").click()
    assert doc(page)["size"]["floors"] == 1
    assert doc(page)["tiles"] == ground
    # stage: the label filter starts on the stage's label and the ticked labels pick the tiles
    tool(page, "tile")
    chips = page.locator("[data-palette-designs] button[data-design]")
    expect(chips).to_have_count(len(ids))  # the stage's loaded tiles, not Seesaw
    search = page.get_by_role("searchbox", name="Search tiles by name")
    search.fill("corn")
    expect(chips).to_have_count(1)
    search.press("Enter")  # must not submit the builder's form
    search.fill("seesaw")
    expect(chips).to_have_count(0)  # its label is not ticked
    page.locator("[data-tile-search-clear]").click()
    expect(chips).to_have_count(len(ids))
    pop = open_picklist(page, 'input[name="tile_labels"]')
    pop.get_by_label("Extras", exact=True).check()
    expect(chips).to_have_count(len(ids) + 1)
    pop.get_by_label(stage_tiles.stage_label(stage), exact=True).uncheck()
    expect(chips).to_have_count(1)
    assert doc(page)["tile_set"]["id"] == ""  # the filter is not part of the map
