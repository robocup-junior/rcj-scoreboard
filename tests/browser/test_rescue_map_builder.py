"""The map editor core on the Maze page, in a real browser: what only a browser sees. Placement rules are
``rescue/tests/test_maze_placement.py``'s, the checks ``rescue/tests/test_map_builder_maze.py``'s;
here the mouse and keys do the editing and the page is read. One test a tool or part of the page,
stages in order on one loaded map."""

import json
from urllib.parse import unquote

import pytest
from playwright.sync_api import expect

from rescue.elements.seeds import seed_types
from rescue.maps.rings import rings_state
from rescue.tests.factories import RescueMazeMapFactory
from rescue.tests.maze_map_editor_helpers import _maze_stage, maze_document
from tests.browser.map_builder import (
    arm,
    at,
    click,
    doc,
    drag,
    elements,
    move,
    open_editor,
    saved_document,
    tool,
    walls,
)

RINGS = {
    "colours": {"K": -2, "R": -1, "Y": 0, "G": 1, "B": 2},
    "states": {"harmed": 2, "stable": 1, "unharmed": 0},
    "other": "fake",
    "count": 5,
}


def maze(host_page, smoke, **kwargs):
    kwargs.setdefault("size", (5, 4, 1))
    stage = _maze_stage(smoke.tournament)
    map_ = RescueMazeMapFactory(stage=stage, definition=maze_document(**kwargs))
    open_editor(host_page, stage, map_)
    return host_page, map_


# --- walls --------------------------------------------------------------------------------------


def test_the_wall_tool_and_the_eraser(host_page, smoke):
    page, _ = maze(host_page, smoke, start=(4, 3, 0))  # off the row the eraser crosses
    # stage: the outer wall cannot be erased
    tool(page, "eraser")
    drag(page, (0.1, 0), (4.9, 0))
    assert walls(page) == []
    assert page.evaluate("rcjEditor.history.canUndo()") is False
    # stage: dragging along edges draws walls and the eraser takes them away
    tool(page, "wall")
    drag(page, (1, 1), (3, 1))
    assert walls(page) == [(1, 1, 0, "north"), (2, 1, 0, "north")]
    tool(page, "eraser")
    drag(page, (1.1, 1), (2.9, 1))
    assert walls(page) == []
    # stage: shift draws one straight run along the longer way
    tool(page, "wall")
    drag(page, (1, 1), (3, 1.8), shift=True)  # a slanted drag becomes a straight run
    assert walls(page) == [(1, 1, 0, "north"), (2, 1, 0, "north")]


# --- shape, fills -------------------------------------------------------------------------------

RIMS = [  # rim, where its + is, where the tile at (2.5, 2.5) is after the add, size after the add
    ("south", (2.5, 4.5), (2.5, 2.5), (5, 5)),
    ("east", (5.5, 2.5), (2.5, 2.5), (6, 5)),
    ("north", (2.5, -0.5), (2.5, 3.5), (6, 6)),
    ("west", (-0.5, 2.5), (3.5, 2.5), (7, 6)),
]


def test_the_shape_tool_takes_tiles_out_and_adds_rows_without_moving_the_view(host_page, smoke):
    page, _ = maze(host_page, smoke)
    tool(page, "shape")
    # stage: a tile goes out and a click brings it back
    click(page, 2.5, 2.5)
    assert doc(page)["holes"] == [[2, 2]]
    click(page, 2.5, 2.5)
    assert doc(page)["holes"] == []
    # stage: a click on the + at a border adds a row or column there; pan, zoom and tiles stay
    page.evaluate("window.scrollBy(0, 150)")  # the tab bar pushes the south rim below the fold
    for rim, rim_at, tile_after, size_after in RIMS:
        page.evaluate("rcjEditor.view.fit()")
        page.evaluate("rcjEditor.view.zoomBy(0.6)")  # room round the map for the + at its border
        page.evaluate("rcjEditor.view.panBy(7, -5)")
        before = page.evaluate("[rcjEditor.view.scale, rcjEditor.view.ox, rcjEditor.view.oy]")
        tile_point = at(page, 2.5, 2.5)
        click(page, *rim_at)
        size = doc(page)["size"]
        assert (size["width"], size["length"]) == size_after, rim
        after = page.evaluate("[rcjEditor.view.scale, rcjEditor.view.ox, rcjEditor.view.oy]")
        # the same tile is under the same pixel, whatever the coordinates the add shifted
        assert at(page, *tile_after) == pytest.approx(tile_point), rim
        # zoom never moves; the pan only follows the coordinates a west or north add shifts
        assert after[0] == before[0], rim
        assert (after[1] == before[1]) == (rim != "west"), rim
        assert (after[2] == before[2]) == (rim != "north"), rim


HOSTILE_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10" onload="window.pwned = 1">'
    '<script>window.pwned = 1</script><circle cx="5" cy="5" r="4" fill="currentColor"/></svg>'
)


GROUP = "Maze victims 2026"


def tick_group(page, on):
    """Tick or untick the row of ``GROUP`` in the palette's pick list (opening its field first)."""
    box = page.locator(f'#palette-groups input[value="{GROUP}"]')
    if not box.is_visible():
        page.locator("[data-palette-groups] [data-pl-pop-btn]").click()
    box.set_checked(on)


def test_the_element_tool_the_palette_and_an_uploaded_icon(host_page, smoke):
    seeds = seed_types("maze")
    black = {**seeds["black"], "icon": {"kind": "svg", "value": HOSTILE_SVG}}
    page, _ = maze(
        host_page, smoke, types=[seeds["start"], seeds["phi"], black], placed=[("black", 4, 3, 0)]
    )
    # stage: unticking a palette group hides its chips and the choice survives a reload
    chip = page.locator('.med-palette [data-arm="phi"]')
    expect(chip).to_have_count(1)
    tick_group(page, False)
    expect(chip).to_have_count(0)
    expect(page.locator('.med-palette [data-arm="start"]')).to_have_count(1)
    page.reload()
    page.wait_for_selector(".med-svg")
    page.evaluate("rcjEditor.view.fit()")
    expect(chip).to_have_count(0)
    tick_group(page, True)
    expect(chip).to_have_count(1)
    # stage: an uploaded svg icon is drawn as an image and no script in it runs
    image = page.locator("g.med-fill image")
    expect(image).to_have_count(1)
    assert unquote(image.get_attribute("href")).startswith("data:image/svg+xml")
    assert "script" not in unquote(image.get_attribute("href"))  # the server cleaned it
    # Even a document that was not cleaned (a draft) is drawn as an image, which runs nothing
    drawn = page.evaluate(
        """(svg) => {
          const node = RCJEditor.draw.icon({ name: "x", icon: { kind: "svg", value: svg } }, 10, "#000");
          document.querySelector("svg").appendChild(node);
          return node.firstChild.tagName;
        }""",
        HOSTILE_SVG,
    )
    assert drawn == "image"
    assert page.evaluate("window.pwned") is None
    # stage: every library type is in the palette and arming one embeds a copy
    assert "smiley" not in {t["id"] for t in doc(page)["types"]}
    expect(page.locator('.med-palette [data-arm="smiley"]')).to_have_count(1)
    arm(page, "smiley")
    assert "smiley" in {t["id"] for t in doc(page)["types"]}
    assert page.evaluate("[rcjEditor.armed, rcjEditor.tool]") == ["smiley", "element"]
    expect(page.locator('.med-palette [data-arm="smiley"]')).to_have_attribute(
        "aria-pressed", "true"
    )
    # stage: the element tool paints one tile a click with a fill type, shift takes it off
    arm(page, "black")
    click(page, 1.5, 2.5)
    click(page, 2.5, 2.5)
    assert sorted(e["tile"][:2] for e in elements(page, "black")) == [[1, 2], [2, 2], [4, 3]]
    click(page, 1.5, 2.5, shift=True)
    assert sorted(e["tile"][:2] for e in elements(page, "black")) == [[2, 2], [4, 3]]


# --- region select ------------------------------------------------------------------------------


def placed(page):
    """The elements on the map but the Start one."""
    return [e for e in elements(page) if e["type"] != "start"]


def select_block(page):
    """Back to the map as loaded (undo all), then the select tool's block: tiles 0..2 by 0..1."""
    page.evaluate("while (rcjEditor.history.canUndo()) rcjEditor.undo()")
    drag(page, (0.5, 0.5), (2.5, 1.5))


def test_a_selected_block_moves_copies_cuts_nudges_and_clears(host_page, smoke):
    page, _ = maze(
        host_page,
        smoke,
        start=(4, 3, 0),  # outside the block
        walls=[(1, 1, 0, "north")],
        placed=[("black", 1, 1, 0), ("phi", 2, 1, 0, "south")],
    )
    # stage: a dragged block moves with what is in it
    select_block(page)
    drag(page, (1.5, 1.5), (1.5, 2.5))  # grab a tile of the block and move it one down
    assert sorted(e["tile"] for e in placed(page)) == [[1, 2, 0], [2, 2, 0]]
    assert walls(page) == [(1, 2, 0, "north")]
    # stage: copy and paste puts the block where the pointer is
    select_block(page)
    page.keyboard.press("Control+c")
    move(page, 2.5, 2.5)
    page.keyboard.press("Control+v")
    assert sorted(e["tile"][:2] for e in elements(page, "black")) == [[1, 1], [3, 3]]
    # stage: duplicate makes a copy beside the block, cut takes it away
    select_block(page)
    page.keyboard.press("Control+d")  # the copy lands below the block and is the selection now
    assert sorted(e["tile"][:2] for e in elements(page, "black")) == [[1, 1], [1, 3]]
    page.keyboard.press("Control+x")
    assert [e["tile"][:2] for e in elements(page, "black")] == [[1, 1]]
    assert len(placed(page)) == 2
    # stage: the arrow keys nudge the block and delete clears it
    select_block(page)
    page.keyboard.press("ArrowRight")
    assert [e["tile"][0] for e in elements(page, "black")] == [2]
    page.keyboard.press("Delete")
    assert placed(page) == [] and walls(page) == []


# --- checks -------------------------------------------------------------------------------------


def test_checks_name_a_floating_tile_and_fix_all_turns_victims_to_a_wall_that_exists(
    host_page, smoke
):
    page, _ = maze(
        host_page,
        smoke,
        walls=[(2, 2, 0, "north")],
        placed=[("phi", 1, 0, 0, "south"), ("psi", 2, 0, 0, "south")],
    )
    # stage: fix-all turns victims to a wall that exists and clears their marks
    expect(page.locator(".med-bad")).to_have_count(2)  # both are marked on the map
    page.locator("[data-fix-all]").click()
    expect(page.locator(".med-bad")).to_have_count(0)
    assert {e["wall"] for e in elements(page) if "wall" in e} == {"north"}
    # stage: a floating tile says which chain of walls is not joined to the outer wall
    click(page, 2.5, 2.5)
    expect(page.locator("[data-why=floating]")).to_contain_text("not joined to the outer wall")
    expect(page.locator(".med-why-wall")).to_have_count(1)  # the chain is marked on the map


# --- the view -----------------------------------------------------------------------------------


def test_the_view_zooms_pans_fits_and_the_page_around_the_map_stays_put(host_page, smoke):
    page, _ = maze(host_page, smoke)
    # stage: the outline of what a click acts on follows the pointer
    tool(page, "wall")
    move(page, 2, 1.9)
    expect(page.locator(".med-layer-interaction .med-hover")).to_have_count(1)
    tool(page, "select")
    move(page, 2.5, 1.5)
    expect(page.locator(".med-layer-interaction .med-hover")).to_have_count(1)
    # stage: the wheel zooms, the hand pans, and the side panel keeps its place by the stage
    fitted = page.evaluate("rcjEditor.view.scale")
    panel = """() => {
        const side = document.querySelector('.med-left').getBoundingClientRect();
        const stage = document.querySelector('.med-stage').getBoundingClientRect();
        return [side.left - stage.left, side.top - stage.top, side.width, side.height];
    }"""
    side_before = page.evaluate(panel)
    page.evaluate("window.scrollTo(0, 150)")
    p = at(page, 2.5, 2)
    page.mouse.move(p["x"], p["y"])
    page.mouse.wheel(0, -400)
    assert page.evaluate("rcjEditor.view.scale") > fitted
    before = page.evaluate("rcjEditor.view.ox")
    tool(page, "hand")
    page.mouse.move(p["x"], p["y"])
    page.mouse.down()
    page.mouse.move(p["x"] + 80, p["y"] + 40, steps=5)
    page.mouse.up()
    assert page.evaluate("rcjEditor.view.ox") > before
    page.locator("[data-floors-add]").click()
    assert page.evaluate(panel) == side_before
    # stage: fit comes back
    page.locator('[data-zoom="fit"]').click()
    assert abs(page.evaluate("rcjEditor.view.scale") - fitted) < 0.01
    # stage: the guide opens in chapters
    page.get_by_role("button", name="Guide").click()
    expect(page.locator('[data-chapter="basic"]')).to_be_visible()
    page.locator('[data-go="keys"]').click()
    expect(page.locator('[data-chapter="keys"]')).to_be_visible()


# --- elements and info cards --------------------------------------------------------------------


def open_card(page, x, y):
    """Click the element at ``(x, y)`` with the Select tool: its card opens."""
    tool(page, "select")
    click(page, x, y)


def close_cards(page):
    for close in page.locator(".med-card-close").all():
        close.click()
    expect(page.locator(".med-card")).to_have_count(0)


def test_victims_sit_on_walls_and_their_cards_show_rings_and_states(host_page, smoke):
    page, _ = maze(host_page, smoke)
    # stage: a victim goes on the wall nearest the pointer and r turns it to a free one
    arm(page, "phi")
    click(page, 1.5, 1.1)
    assert [(e["tile"], e["wall"]) for e in elements(page, "phi")] == [([1, 1, 0], "north")]
    page.keyboard.press("r")
    assert elements(page, "phi")[0]["wall"] == "east"
    # stage: the dial snaps a dragged victim to the nearest wall
    click(page, 3.5, 1.1)  # a second one, still on the north wall
    tool(page, "select")
    drag(page, (3.05, 1.5), (3.5, 1.95))  # the dial's west notch, turned to the south
    assert elements(page, "phi")[1]["wall"] == "south"
    close_cards(page)
    # stage: a generated target shows the state its rings make and a ring edit follows
    arm(page, "cognitive")
    click(page, 1.5, 2.1)
    open_card(page, 1.5, 2.19)
    page.locator('[data-generate="harmed"]').click()
    first = elements(page, "cognitive")[0]["attrs"]["rings"]
    assert rings_state(first, RINGS) == "harmed"
    expect(page.locator(".rings-state")).to_have_attribute("data-state", "harmed")
    page.locator('[data-generate="harmed"]').click()  # pressing again draws another
    assert elements(page, "cognitive")[0]["attrs"]["rings"] != first
    page.locator('.rings-ring[data-ring="0"]').click()
    page.locator('.rings-swatch[data-colour="B"]').click()
    rings = elements(page, "cognitive")[0]["attrs"]["rings"]
    assert rings[0] == "B"
    expect(page.locator(".rings-state")).to_have_attribute("data-state", rings_state(rings, RINGS))
    close_cards(page)
    # stage: a victim's state offers unharmed and the element records it
    arm(page, "smiley")
    click(page, 3.5, 2.1)
    open_card(page, 3.5, 2.19)
    states = page.locator(".med-card .inspector-option[data-value]")
    assert [b.get_attribute("data-value") for b in states.all()][-3:] == [
        "harmed",
        "stable",
        "unharmed",
    ]
    page.locator('.med-card .inspector-option[data-value="unharmed"]').click()
    assert elements(page, "smiley")[0]["attrs"]["state"] == "unharmed"


def test_info_cards_open_stack_drag_and_close(host_page, smoke):
    page, _ = maze(host_page, smoke, placed=[("phi", 1, 0, 0, "north"), ("psi", 2, 2, 0, "north")])
    # stage: a click on an element opens a card and its x closes it
    open_card(page, 1.5, 0.19)
    expect(page.locator(".med-card")).to_have_count(1)
    expect(page.locator(".med-card .inspector-title")).to_have_text(
        seed_types("maze")["phi"]["name"]
    )
    page.locator(".med-card-close").click()
    expect(page.locator(".med-card")).to_have_count(0)
    # stage: several cards stay open and a click outside the map closes them all
    open_card(page, 1.5, 0.19)
    click(page, 2.5, 2.19)
    expect(page.locator(".med-card[data-card='element']")).to_have_count(2)
    page.locator("[data-tool-hint]").click()  # outside the map
    expect(page.locator(".med-card")).to_have_count(0)
    # stage: a card is dragged by its title and the map is not touched
    open_card(page, 1.5, 0.19)
    head = page.locator(".med-card-head")
    before = head.bounding_box()
    page.mouse.move(before["x"] + 20, before["y"] + 10)
    page.mouse.down()
    page.mouse.move(before["x"] + 20, before["y"] + 90, steps=6)
    page.mouse.up()
    after = head.bounding_box()
    assert round(after["y"] - before["y"]) == 80
    assert page.evaluate("rcjEditor.selection.kind") == "element"
    page.locator(".med-card-close").click()
    # stage: the card of a deleted element closes
    open_card(page, 1.5, 0.19)
    click(page, 2.5, 2.19)
    expect(page.locator(".med-card")).to_have_count(2)
    page.keyboard.press("Delete")  # the second one is selected
    expect(page.locator(".med-card")).to_have_count(1)
    assert (len(elements(page, "phi")), elements(page, "psi")) == (1, [])


# --- floors -------------------------------------------------------------------------------------


def test_floors_are_added_and_removed_and_a_floor_change_has_a_partner(host_page, smoke):
    page, _ = maze(host_page, smoke)
    # stage: numbered tabs with add; an empty floor goes without asking
    expect(page.locator("[data-floors] [data-floor]")).to_have_count(1)
    expect(page.locator("[data-floors-remove]")).to_have_count(0)  # the only floor stays
    page.locator("[data-floors-add]").click()
    assert doc(page)["size"]["floors"] == 2
    page.locator('[data-floor="1"]').click()
    assert page.evaluate("rcjEditor.floor") == 1
    page.locator("[data-floors-remove]").click()
    assert doc(page)["size"]["floors"] == 1
    assert page.evaluate("rcjEditor.floor") == 0
    # stage: removing a floor with content asks first and names what goes
    page.locator("[data-floors-add]").click()
    page.locator('[data-floor="1"]').click()
    tool(page, "wall")
    drag(page, (1, 1), (3, 1))
    page.locator("[data-floors-remove]").click()
    assert doc(page)["size"]["floors"] == 2  # not yet
    confirm = page.locator("[data-floors-ask]")
    expect(confirm).to_contain_text("2 walls")
    page.locator("[data-floors-keep]").click()
    expect(confirm).to_have_count(0)
    assert doc(page)["size"]["floors"] == 2
    page.locator("[data-floors-remove]").click()
    page.locator("button[data-floors-confirm]").click()
    assert doc(page)["size"]["floors"] == 1
    assert walls(page) == []
    # stage: a floor in the middle can be removed and the floors above come down
    page.locator("[data-floors-add]").click()
    page.locator("[data-floors-add]").click()
    page.locator('[data-floor="2"]').click()
    drag(page, (1, 1), (2, 1))
    page.locator('[data-floor="1"]').click()
    page.locator("[data-floors-remove]").click()  # floor 1 is empty
    assert doc(page)["size"]["floors"] == 2
    assert walls(page) == [(1, 1, 1, "north")]  # what was on the top floor is now on floor 2
    assert page.evaluate("rcjEditor.floor") == 1
    # stage: a floor change shows its partner on the other floor and stores it once
    page.locator('[data-floor="0"]').click()
    tool(page, "select")
    click(page, 1.5, 1.5)
    page.locator("[data-add-floor-change]").click()
    assert [(e["tile"], e["attrs"]["to"]) for e in elements(page, "floor_change")] == [
        ([1, 1, 0], 1)
    ]
    page.locator('[data-floor="1"]').click()
    expect(page.locator(".med-partner")).to_have_count(1)
    assert len(elements(page, "floor_change")) == 1


# --- the page -----------------------------------------------------------------------------------


def draft_written(page):
    """Wait for the builder's delayed local draft to be in this browser's storage."""
    page.wait_for_function("Object.keys(localStorage).some((k) => k.startsWith('rcj-map-draft:'))")


@pytest.mark.console_errors_ok("The restored map draft is older than the saved map.")
def test_the_form_saves_and_an_unsaved_map_warns_before_leaving_and_the_draft_comes_back(
    host_page, smoke
):
    page, map_ = maze(host_page, smoke)
    # stage: undo of a league type change puts the radio back and the save posts it
    standard = page.locator("[data-map-league-type][value=standard]")
    assert standard.is_checked()
    page.locator("[data-map-league-type][value=entry]").evaluate("r => r.click()")
    assert doc(page)["league_type"] == "entry"
    page.locator("[data-builder-undo]").click()
    assert standard.is_checked()
    page.locator("[data-builder-form]").evaluate(
        "f => f.dispatchEvent(new Event('submit', {cancelable: true}))"
    )
    posted = json.loads(page.locator("input[name=definition_json]").input_value())
    assert posted["league_type"] == "standard"
    # stage: saving posts the document and the page comes back with it
    tool(page, "wall")
    drag(page, (1, 1), (2, 1))
    with page.expect_navigation():
        page.get_by_role("button", name="Save map").click()
    page.wait_for_selector(".med-svg")
    assert {"x": 1, "y": 1, "z": 0, "side": "north"} in saved_document(map_)["walls"]
    assert walls(page) == [(1, 1, 0, "north")]
    assert json.loads(page.locator("#map-document").text_content())["walls"]
    # stage: an unsaved map warns before leaving and the draft comes back
    page.evaluate("rcjEditor.view.fit()")
    tool(page, "wall")
    drag(page, (2, 1), (3, 1))
    draft_written(page)
    map_.refresh_from_db()
    map_.name = "Edited while I was away"
    map_.save()
    kinds = []
    page.once("dialog", lambda d: (kinds.append(d.type), d.accept()))
    page.reload()
    assert kinds == ["beforeunload"]
    expect(page.locator("[data-draft-banner]")).to_be_visible()
    page.locator("[data-draft-restore]").click()
    assert walls(page) == [(1, 1, 0, "north"), (2, 1, 0, "north")]
    with page.expect_navigation() as saved:
        page.get_by_role("button", name="Save map").click()
    assert saved.value.status == 409
    assert len(saved_document(map_)["walls"]) == 1  # the 409 saved nothing
