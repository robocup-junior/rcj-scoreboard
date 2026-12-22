"""The map editor core on the Maze page, in a real browser: what only a browser sees. Placement rules are
``rescue/tests/test_maze_placement.py``'s, the checks ``rescue/tests/test_map_builder_maze.py``'s;
here the mouse and keys do the editing and the page is read. One rule a test."""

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


def test_dragging_along_edges_draws_walls_and_the_eraser_takes_them_away(host_page, smoke):
    page, _ = maze(host_page, smoke)
    tool(page, "wall")
    drag(page, (1, 1), (3, 1))
    assert walls(page) == [(1, 1, 0, "north"), (2, 1, 0, "north")]
    tool(page, "eraser")
    drag(page, (1.1, 1), (2.9, 1))
    assert walls(page) == []


def test_shift_draws_one_straight_run_along_the_longer_way(host_page, smoke):
    page, _ = maze(host_page, smoke)
    tool(page, "wall")
    drag(page, (1, 1), (3, 1.8), shift=True)  # a slanted drag becomes a straight run
    assert walls(page) == [(1, 1, 0, "north"), (2, 1, 0, "north")]


def test_the_outer_wall_cannot_be_drawn_over_or_erased(host_page, smoke):
    page, _ = maze(host_page, smoke, start=(4, 3, 0))  # off the row the eraser crosses
    tool(page, "eraser")
    drag(page, (0.1, 0), (4.9, 0))
    assert walls(page) == []
    assert page.evaluate("rcjEditor.history.canUndo()") is False


# --- shape, fills -------------------------------------------------------------------------------


def test_the_shape_tool_takes_a_tile_out_and_a_click_brings_it_back(host_page, smoke):
    page, _ = maze(host_page, smoke)
    tool(page, "shape")
    click(page, 2.5, 2.5)
    assert doc(page)["holes"] == [[2, 2]]
    click(page, 2.5, 2.5)
    assert doc(page)["holes"] == []


def test_the_shape_tool_adds_a_row_at_the_border_where_you_click(host_page, smoke):
    page, _ = maze(host_page, smoke)
    tool(page, "shape")
    page.evaluate("rcjEditor.view.zoomBy(0.5)")  # room round the map for the + at its border
    click(page, 2.5, 4.5)  # the + below the last row
    assert doc(page)["size"] == {"width": 5, "length": 5, "floors": 1}


@pytest.mark.parametrize(
    ("rim", "rim_at", "tile_before", "tile_after"),
    [
        ("south", (2.5, 4.5), (2.5, 2.5), (2.5, 2.5)),
        ("east", (5.5, 2.5), (2.5, 2.5), (2.5, 2.5)),
        ("north", (2.5, -0.5), (2.5, 2.5), (2.5, 3.5)),
        ("west", (-0.5, 2.5), (2.5, 2.5), (3.5, 2.5)),
    ],
)
def test_adding_a_row_or_column_leaves_the_pan_and_zoom_and_the_tiles_where_they_were(
    host_page, smoke, rim, rim_at, tile_before, tile_after
):
    page, _ = maze(host_page, smoke)
    tool(page, "shape")
    page.evaluate("rcjEditor.view.zoomBy(0.6)")  # room round the map for the + at its border
    page.evaluate("rcjEditor.view.panBy(7, -5)")
    page.evaluate(
        "window.scrollBy(0, 150)"
    )  # the tab bar above the map pushes its south rim below the fold
    before = page.evaluate("[rcjEditor.view.scale, rcjEditor.view.ox, rcjEditor.view.oy]")
    tile_point = at(page, *tile_before)
    click(page, *rim_at)
    size = doc(page)["size"]
    assert (size["width"] + size["length"]) == 10  # one added
    after = page.evaluate("[rcjEditor.view.scale, rcjEditor.view.ox, rcjEditor.view.oy]")
    # the same tile is under the same pixel, whatever the coordinates the add shifted
    assert at(page, *tile_after) == pytest.approx(tile_point)
    # zoom never moves; the pan only follows the coordinates a west or north add shifts
    assert after[0] == before[0]
    assert (after[1] == before[1]) == (rim != "west")
    assert (after[2] == before[2]) == (rim != "north")


def test_the_element_tool_paints_one_tile_a_click_with_a_fill_type_and_shift_takes_it_off(
    host_page, smoke
):
    page, _ = maze(host_page, smoke)
    arm(page, "black")
    click(page, 1.5, 2.5)
    click(page, 2.5, 2.5)
    assert sorted(e["tile"][0] for e in elements(page, "black")) == [1, 2]
    click(page, 1.5, 2.5, shift=True)
    assert [e["tile"][0] for e in elements(page, "black")] == [2]


# --- icons --------------------------------------------------------------------------------------

HOSTILE_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10" onload="window.pwned = 1">'
    '<script>window.pwned = 1</script><circle cx="5" cy="5" r="4" fill="currentColor"/></svg>'
)


def test_an_uploaded_svg_icon_is_drawn_as_an_image_and_no_script_in_it_runs(host_page, smoke):
    icon = {"kind": "svg", "value": HOSTILE_SVG}
    black = {**seed_types("maze")["black"], "icon": icon}
    page, _ = maze(
        host_page, smoke, types=[seed_types("maze")["start"], black], placed=[("black", 1, 1, 0)]
    )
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


# --- region select ------------------------------------------------------------------------------


def placed(page):
    """The elements on the map but the Start one."""
    return [e for e in elements(page) if e["type"] != "start"]


def region_map(host_page, smoke):
    page, map_ = maze(
        host_page,
        smoke,
        start=(4, 3, 0),  # outside the block
        walls=[(1, 1, 0, "north")],
        placed=[("black", 1, 1, 0), ("phi", 2, 1, 0, "south")],
    )
    drag(page, (0.5, 0.5), (2.5, 1.5))  # the select tool: tiles 0..2 by 0..1
    return page, map_


def test_a_dragged_block_moves_with_what_is_in_it(host_page, smoke):
    page, _ = region_map(host_page, smoke)
    drag(page, (1.5, 1.5), (1.5, 2.5))  # grab a tile of the block and move it one down
    assert sorted(e["tile"] for e in placed(page)) == [[1, 2, 0], [2, 2, 0]]
    assert walls(page) == [(1, 2, 0, "north")]


def test_copy_and_paste_puts_the_block_where_the_pointer_is(host_page, smoke):
    page, _ = region_map(host_page, smoke)
    page.keyboard.press("Control+c")
    move(page, 2.5, 2.5)
    page.keyboard.press("Control+v")
    assert sorted(e["tile"][:2] for e in elements(page, "black")) == [[1, 1], [3, 3]]


def test_cut_takes_the_block_away_and_duplicate_makes_a_copy_beside_it(host_page, smoke):
    page, _ = region_map(host_page, smoke)
    page.keyboard.press("Control+d")  # the copy lands below the block and is the selection now
    assert sorted(e["tile"][:2] for e in elements(page, "black")) == [[1, 1], [1, 3]]
    page.keyboard.press("Control+x")
    assert [e["tile"][:2] for e in elements(page, "black")] == [[1, 1]]
    assert len(placed(page)) == 2


def test_the_arrow_keys_nudge_the_block_and_delete_clears_it(host_page, smoke):
    page, _ = region_map(host_page, smoke)
    page.keyboard.press("ArrowRight")
    assert [e["tile"][0] for e in elements(page, "black")] == [2]
    page.keyboard.press("Delete")
    assert placed(page) == [] and walls(page) == []


def test_a_floating_tile_says_which_chain_of_walls_is_not_joined_to_the_outer_wall(
    host_page, smoke
):
    page, _ = maze(host_page, smoke, walls=[(2, 2, 0, "north")])
    click(page, 2.5, 2.5)
    expect(page.locator("[data-why=floating]")).to_contain_text("not joined to the outer wall")
    expect(page.locator(".med-why-wall")).to_have_count(1)  # the chain is marked on the map


# --- zoom, pan, fit -----------------------------------------------------------------------------


def test_the_wheel_zooms_the_hand_pans_and_fit_comes_back(host_page, smoke):
    page, _ = maze(host_page, smoke)
    fitted = page.evaluate("rcjEditor.view.scale")
    p = at(page, 2.5, 2)
    page.mouse.move(p["x"], p["y"])
    page.mouse.wheel(0, -400)
    zoomed = page.evaluate("rcjEditor.view.scale")
    assert zoomed > fitted
    before = page.evaluate("rcjEditor.view.ox")
    tool(page, "hand")
    page.mouse.move(p["x"], p["y"])
    page.mouse.down()
    page.mouse.move(p["x"] + 80, p["y"], steps=5)
    page.mouse.up()
    assert page.evaluate("rcjEditor.view.ox") > before
    page.locator('[data-zoom="fit"]').click()
    assert abs(page.evaluate("rcjEditor.view.scale") - fitted) < 0.01


def test_the_side_panel_keeps_its_place_by_the_stage_whatever_the_page_and_the_map_do(
    host_page, smoke
):
    page, _ = maze(host_page, smoke)
    panel = """() => {
        const side = document.querySelector('.med-left').getBoundingClientRect();
        const stage = document.querySelector('.med-stage').getBoundingClientRect();
        return [side.left - stage.left, side.top - stage.top, side.width, side.height];
    }"""
    before = page.evaluate(panel)
    page.evaluate("window.scrollTo(0, 150)")
    p = at(page, 2.5, 2)
    page.mouse.move(p["x"], p["y"])
    page.mouse.wheel(0, -300)
    tool(page, "hand")
    page.mouse.down()
    page.mouse.move(p["x"] + 60, p["y"] + 40, steps=4)
    page.mouse.up()
    page.locator("[data-floors-add]").click()
    assert page.evaluate(panel) == before


# --- elements -----------------------------------------------------------------------------------


def test_a_victim_goes_on_the_wall_nearest_the_pointer_and_r_turns_it_to_a_free_one(
    host_page, smoke
):
    page, _ = maze(host_page, smoke)
    arm(page, "phi")
    click(page, 1.5, 1.1)
    assert [(e["tile"], e["wall"]) for e in elements(page, "phi")] == [([1, 1, 0], "north")]
    page.keyboard.press("r")
    assert elements(page, "phi")[0]["wall"] == "east"


def test_the_dial_snaps_a_dragged_victim_to_the_nearest_wall(host_page, smoke):
    page, _ = maze(host_page, smoke)
    arm(page, "phi")
    click(page, 1.5, 1.1)
    tool(page, "select")
    drag(page, (1.05, 1.5), (1.5, 1.95))  # the dial's west notch, turned to the south
    assert elements(page, "phi")[0]["wall"] == "south"


def test_a_generated_target_shows_the_state_its_rings_make_and_a_ring_edit_follows(
    host_page, smoke
):
    page, _ = maze(host_page, smoke)
    arm(page, "cognitive")
    click(page, 1.5, 1.1)
    open_card(page, 1.5, 1.19)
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


def test_a_victims_state_offers_unharmed_and_the_element_records_it(host_page, smoke):
    page, _ = maze(host_page, smoke)
    arm(page, "smiley")
    click(page, 1.5, 1.1)
    open_card(page, 1.5, 1.19)
    states = page.locator(".med-card .inspector-option[data-value]")
    assert [b.get_attribute("data-value") for b in states.all()][-3:] == [
        "harmed",
        "stable",
        "unharmed",
    ]
    page.locator('.med-card .inspector-option[data-value="unharmed"]').click()
    assert elements(page, "smiley")[0]["attrs"]["state"] == "unharmed"


def test_every_library_type_is_in_the_palette_and_arming_one_embeds_a_copy(host_page, smoke):
    page, _ = maze(host_page, smoke, types=[seed_types("maze")["start"], seed_types("maze")["phi"]])
    assert "black" not in {t["id"] for t in doc(page)["types"]}
    expect(page.locator('.med-palette [data-arm="black"]')).to_have_count(1)
    arm(page, "black")
    assert "black" in {t["id"] for t in doc(page)["types"]}
    assert page.evaluate("[rcjEditor.armed, rcjEditor.tool]") == ["black", "element"]
    expect(page.locator('.med-palette [data-arm="black"]')).to_have_attribute(
        "aria-pressed", "true"
    )


# --- info cards ---------------------------------------------------------------------------------


def open_card(page, x, y):
    """Click the element at ``(x, y)`` with the Select tool: its card opens."""
    tool(page, "select")
    click(page, x, y)


def two_victims(host_page, smoke):
    return maze(host_page, smoke, placed=[("phi", 1, 0, 0, "north"), ("psi", 2, 2, 0, "north")])


def test_a_click_on_an_element_opens_a_card_and_its_x_closes_it(host_page, smoke):
    page, _ = two_victims(host_page, smoke)
    open_card(page, 1.5, 0.19)
    expect(page.locator(".med-card")).to_have_count(1)
    expect(page.locator(".med-card .inspector-title")).to_have_text(
        seed_types("maze")["phi"]["name"]
    )
    page.locator(".med-card-close").click()
    expect(page.locator(".med-card")).to_have_count(0)


def test_several_cards_stay_open_and_a_click_outside_the_map_closes_them_all(host_page, smoke):
    page, _ = two_victims(host_page, smoke)
    open_card(page, 1.5, 0.19)
    click(page, 2.5, 2.19)
    expect(page.locator(".med-card[data-card='element']")).to_have_count(2)
    page.locator("[data-tool-hint]").click()  # outside the map
    expect(page.locator(".med-card")).to_have_count(0)


def test_a_card_is_dragged_by_its_title_and_the_map_is_not_touched(host_page, smoke):
    page, _ = two_victims(host_page, smoke)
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


def test_the_card_of_a_deleted_element_closes(host_page, smoke):
    page, _ = two_victims(host_page, smoke)
    open_card(page, 1.5, 0.19)
    click(page, 2.5, 2.19)
    expect(page.locator(".med-card")).to_have_count(2)
    page.keyboard.press("Delete")  # the second one is selected
    expect(page.locator(".med-card")).to_have_count(1)
    assert (len(elements(page, "phi")), elements(page, "psi")) == (1, [])


# --- checks -------------------------------------------------------------------------------------


def test_fix_all_turns_victims_to_a_wall_that_exists_and_clears_their_marks(host_page, smoke):
    page, _ = maze(host_page, smoke, placed=[("phi", 1, 0, 0, "south"), ("psi", 2, 0, 0, "south")])
    expect(page.locator(".med-bad")).to_have_count(2)  # both are marked on the map
    page.locator("[data-fix-all]").click()
    expect(page.locator(".med-bad")).to_have_count(0)
    assert {e["wall"] for e in elements(page) if "wall" in e} == {"north"}


# --- floors -------------------------------------------------------------------------------------


def test_floors_are_numbered_tabs_with_add_and_an_empty_floor_goes_without_asking(host_page, smoke):
    page, _ = maze(host_page, smoke)
    expect(page.locator("[data-floors] [data-floor]")).to_have_count(1)
    expect(page.locator("[data-floors-remove]")).to_have_count(0)  # the only floor stays
    page.locator("[data-floors-add]").click()
    assert doc(page)["size"]["floors"] == 2
    page.locator('[data-floor="1"]').click()
    assert page.evaluate("rcjEditor.floor") == 1
    page.locator("[data-floors-remove]").click()
    assert doc(page)["size"]["floors"] == 1
    assert page.evaluate("rcjEditor.floor") == 0


def test_removing_a_floor_with_content_asks_first_and_names_what_goes(host_page, smoke):
    page, _ = maze(host_page, smoke, size=(4, 3, 2))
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


def test_a_floor_in_the_middle_can_be_removed_and_the_floors_above_come_down(host_page, smoke):
    page, _ = maze(host_page, smoke, size=(4, 3, 3))
    page.locator('[data-floor="2"]').click()
    tool(page, "wall")
    drag(page, (1, 1), (2, 1))
    page.locator('[data-floor="1"]').click()
    page.locator("[data-floors-remove]").click()  # floor 2 is empty
    assert doc(page)["size"]["floors"] == 2
    assert walls(page) == [(1, 1, 1, "north")]  # what was on the top floor is now on floor 2
    assert page.evaluate("rcjEditor.floor") == 1


def test_a_floor_change_shows_its_partner_on_the_other_floor_and_stores_it_once(host_page, smoke):
    page, _ = maze(host_page, smoke, size=(4, 3, 2))
    click(page, 1.5, 1.5)
    page.locator("[data-add-floor-change]").click()
    assert [(e["tile"], e["attrs"]["to"]) for e in elements(page, "floor_change")] == [
        ([1, 1, 0], 1)
    ]
    page.locator('[data-floor="1"]').click()
    expect(page.locator(".med-partner")).to_have_count(1)
    assert len(elements(page, "floor_change")) == 1


# --- the page -----------------------------------------------------------------------------------


def test_the_outline_of_what_a_click_acts_on_follows_the_pointer(host_page, smoke):
    page, _ = maze(host_page, smoke)
    tool(page, "wall")
    move(page, 2, 1.9)
    expect(page.locator(".med-layer-interaction .med-hover")).to_have_count(1)
    tool(page, "select")
    move(page, 2.5, 1.5)
    expect(page.locator(".med-layer-interaction .med-hover")).to_have_count(1)


@pytest.mark.console_errors_ok("The restored map draft is older than the saved map.")
def test_an_unsaved_map_warns_before_leaving_and_the_draft_comes_back(host_page, smoke):
    """Wait for the builder's delayed local draft to be written before reloading."""
    page, map_ = maze(host_page, smoke)
    tool(page, "wall")
    drag(page, (1, 1), (2, 1))
    page.wait_for_timeout(900)  # the draft is written a moment after the change
    kinds = []
    map_.name = "Edited while I was away"
    map_.save()
    page.once("dialog", lambda d: (kinds.append(d.type), d.accept()))
    page.reload()
    assert kinds == ["beforeunload"]
    expect(page.locator("[data-draft-banner]")).to_be_visible()
    page.locator("[data-draft-restore]").click()
    assert walls(page) == [(1, 1, 0, "north")]
    with page.expect_navigation() as saved:
        page.get_by_role("button", name="Save map").click()
    assert saved.value.status == 409
    assert not saved_document(map_)["walls"]


def test_saving_posts_the_document_and_the_page_comes_back_with_it(host_page, smoke):
    page, map_ = maze(host_page, smoke)
    tool(page, "wall")
    drag(page, (1, 1), (2, 1))
    with page.expect_navigation():
        page.get_by_role("button", name="Save map").click()
    page.wait_for_selector(".med-svg")
    assert {"x": 1, "y": 1, "z": 0, "side": "north"} in saved_document(map_)["walls"]
    assert walls(page) == [(1, 1, 0, "north")]
    assert json.loads(page.locator("#map-document").text_content())["walls"]


def test_the_guide_opens_in_chapters(host_page, smoke):
    page, _ = maze(host_page, smoke)
    page.get_by_role("button", name="Guide").click()
    expect(page.locator('[data-chapter="basic"]')).to_be_visible()
    page.locator('[data-go="keys"]').click()
    expect(page.locator('[data-chapter="keys"]')).to_be_visible()


def test_undo_of_a_league_type_change_puts_the_radio_back_and_the_save_posts_it(host_page, smoke):
    page, _ = maze(host_page, smoke)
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
