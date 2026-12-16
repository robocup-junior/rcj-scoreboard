"""The Line tile editor in a real browser: drawing with the mouse, the edge point dots, undo, snap,
colours, the marker preview, the role; and the tile library's bulk bar.

What the shapes mean (which edge points they give, what joins, what a marker does) is
``rescue/tests/test_tile_connections.py``'s; here a shape is drawn on the page and the read-out the
server gives back is read.
"""

import json
from pathlib import Path

import pytest
from django.conf import settings
from django.test import Client
from django.urls import reverse
from playwright.sync_api import expect

from core.tests.factories import UserFactory
from rescue.maps.tile_library import library
from rescue.models import RescueTileDesign

from .conftest import open_picklist

FIXTURES = Path(__file__).parents[2] / "rescue/tests/fixtures"


def _sign_in(context, live_server):
    client = Client()
    client.force_login(UserFactory(is_superuser=True, is_staff=True))
    cookie = client.cookies[settings.SESSION_COOKIE_NAME]
    context.add_cookies([{"name": cookie.key, "value": cookie.value, "url": live_server.url}])


def _editor(page, context, live_server):
    _sign_in(context, live_server)
    page.set_viewport_size({"width": 1280, "height": 1400})  # the whole tile in view: no scrolling
    page.goto(reverse("rescue_tiles:library_new"))
    canvas = page.locator("[data-canvas]")

    def at(x_mm, y_mm):
        box = canvas.bounding_box()  # the page can shift while a shape is being drawn
        # the canvas shows 12 mm of margin round the 300 mm tile (viewBox -12 to 312)
        return (
            box["x"] + (x_mm + 12) / 324 * box["width"],
            box["y"] + (y_mm + 12) / 324 * box["height"],
        )

    def click(x_mm, y_mm):
        page.mouse.click(*at(x_mm, y_mm))

    click.move = lambda x_mm, y_mm: page.mouse.move(*at(x_mm, y_mm))
    click.at = at
    return click


def _shapes(page):
    return json.loads(page.locator("input[name=shapes]").input_value())


def test_a_line_drawn_from_left_to_right_shows_its_edge_points_and_is_saved(
    page, context, live_server
):
    click = _editor(page, context, live_server)
    page.get_by_role("button", name="Line", exact=True).click()
    click(0, 150)
    click(300, 150)
    expect(page.locator("[data-edge]")).to_have_count(2)
    expect(page.locator("[data-edge=west]")).to_have_count(1)
    expect(page.locator("[data-edge=east]")).to_have_count(1)
    expect(page.locator("[data-joins]")).to_have_text("Connects left and right")
    page.get_by_label("Name", exact=True).fill("straight")
    page.get_by_role("button", name="Save").click()
    page.wait_for_url("**/rescue-line-tiles/")
    tile = RescueTileDesign.objects.get(name="straight")
    assert tile.edges == [{"side": "east", "at": 150}, {"side": "west", "at": 150}]


def test_undo_takes_the_last_shape_back_and_its_edge_points_go_with_it(page, context, live_server):
    click = _editor(page, context, live_server)
    page.keyboard.press("l")
    click(0, 150)
    click(300, 150)
    expect(page.locator("[data-shape]")).to_have_count(1)
    page.get_by_role("button", name="Undo").click()
    expect(page.locator("[data-shape]")).to_have_count(0)
    expect(page.locator("[data-edge]")).to_have_count(0)
    expect(page.locator("[data-joins]")).to_have_text("Joins no edges")
    page.get_by_role("button", name="Redo").click()
    expect(page.locator("[data-edge]")).to_have_count(2)


def test_points_snap_to_the_10_mm_grid_until_snap_is_switched_off(page, context, live_server):
    click = _editor(page, context, live_server)
    page.keyboard.press("l")
    click(33, 152)
    click(97, 148)
    assert _shapes(page)[0]["points"] == [[30, 150], [100, 150]]
    page.get_by_role("checkbox", name="Snap to").uncheck()
    click(33, 40)
    click(97, 40)
    points = _shapes(page)[1]["points"]
    assert points[0][0] % 10 != 0 or points[1][0] % 10 != 0


def test_the_snap_size_is_a_field_that_the_next_points_follow_and_the_browser_keeps(
    page, context, live_server
):
    click = _editor(page, context, live_server)
    size = page.get_by_label("Snap size in mm")
    expect(size).to_have_value("10")
    size.fill("25")
    page.keyboard.press("l")
    click(33, 152)
    click(97, 148)
    assert _shapes(page)[0]["points"] == [[25, 150], [100, 150]]
    page.reload()
    expect(page.get_by_label("Snap size in mm")).to_have_value("25")


def test_a_point_near_the_border_snaps_onto_it_so_the_line_reaches_the_edge(
    page, context, live_server
):
    click = _editor(page, context, live_server)
    page.get_by_role("checkbox", name="Snap to").uncheck()
    page.keyboard.press("l")
    click(2, 120)
    click(298, 120)
    assert _shapes(page)[0]["points"] == [[0, 120], [300, 120]]
    expect(page.locator("[data-edge]")).to_have_count(2)


def test_a_filled_area_takes_a_swatch_or_a_custom_colour(page, context, live_server):
    click = _editor(page, context, live_server)
    page.get_by_role("button", name="Red", exact=True).click()
    page.get_by_role("button", name="Filled area").click()
    for point in ((100, 100), (200, 100), (200, 200)):
        click(*point)
    page.keyboard.press("Enter")
    assert _shapes(page)[0]["colour"] == "#d62828"
    page.get_by_label("Custom colour").fill("#7c3aed")
    for point in ((20, 20), (80, 20), (80, 80)):
        click(*point)
    page.keyboard.press("Enter")
    assert _shapes(page)[1]["colour"] == "#7c3aed"
    expect(page.locator("[data-shape=area]")).to_have_count(2)


def _two_bars(page, click):
    page.keyboard.press("l")
    click(0, 100)
    click(300, 100)
    click(0, 200)
    click(300, 200)
    page.keyboard.press("c")


def test_select_changes_the_colour_and_width_of_one_drawn_line_and_undo_restores_it(
    page, context, live_server
):
    click = _editor(page, context, live_server)
    _two_bars(page, click)
    click(150, 100)
    expect(page.locator("[data-applies]")).to_have_text("Selected: 1 shape")
    page.get_by_role("button", name="Red", exact=True).click()
    page.locator("[data-width]").fill("30")
    top, bottom = _shapes(page)
    assert (top["colour"], top["width"]) == ("#d62828", 30)
    assert (bottom["colour"], bottom["width"]) == ("#000000", 15)
    page.get_by_role("button", name="Undo").click()  # the width and the colour are one step each
    assert _shapes(page)[0]["width"] == 15
    page.get_by_role("button", name="Undo").click()
    assert _shapes(page)[0]["colour"] == "#000000"
    expect(page.locator("[data-applies]")).to_have_text("New lines")


def test_shift_adds_a_line_to_the_selection_and_a_box_round_lines_selects_them(
    page, context, live_server
):
    click = _editor(page, context, live_server)
    _two_bars(page, click)
    click(150, 100)
    page.keyboard.down("Shift")
    click(150, 200)
    page.keyboard.up("Shift")
    expect(page.locator("[data-applies]")).to_have_text("Selected: 2 shapes")
    page.locator("[data-width]").fill("8")
    assert [s["width"] for s in _shapes(page)] == [8, 8]
    page.locator("[data-canvas]").focus()
    page.keyboard.press("Escape")
    expect(page.locator("[data-applies]")).to_have_text("New lines")
    page.mouse.move(*click_at(page, 20, 60))
    page.mouse.down()
    page.mouse.move(*click_at(page, 280, 240))
    page.mouse.up()
    expect(page.locator("[data-applies]")).to_have_text("Selected: 2 shapes")
    page.keyboard.press("Delete")
    assert _shapes(page) == []


def click_at(page, x_mm, y_mm):
    box = page.locator("[data-canvas]").bounding_box()
    return (
        box["x"] + (x_mm + 12) / 324 * box["width"],
        box["y"] + (y_mm + 12) / 324 * box["height"],
    )


def _tee(page, click):
    """A bar across the tile and a stem down to it from the top: an intersection at the middle."""
    page.keyboard.press("l")
    click(0, 150)
    click(300, 150)
    click(150, 0)
    click(150, 150)
    page.keyboard.press("m")


def test_the_marker_preview_snaps_beside_the_line_and_a_click_places_it_oriented_along_it(
    page, context, live_server
):
    click = _editor(page, context, live_server)
    _tee(page, click)
    click.move(100, 138)  # above the bar, left of the stem
    expect(page.locator("[data-ghost=snapped]")).to_have_count(1)
    click(100, 138)
    (marker,) = [s for s in _shapes(page) if s["kind"] == "marker"]
    # heading for the stem's junction (right), 7.5 mm of line plus 12.5 mm of marker above the bar
    assert marker["angle"] == 0 and marker["colour"] == "#00a551"
    assert marker["points"][0] == pytest.approx([100, 130], abs=2)
    click.move(60, 60)  # away from every line: grey, and a click places nothing
    expect(page.locator("[data-ghost=none]")).to_have_count(1)
    expect(page.locator("[data-status]")).to_contain_text("Move next to a line")
    click(60, 60)
    assert len([s for s in _shapes(page) if s["kind"] == "marker"]) == 1


def test_a_marker_beside_a_slanting_line_is_turned_with_it_and_has_no_arrow(
    page, context, live_server
):
    click = _editor(page, context, live_server)
    page.keyboard.press("l")
    click(0, 300)
    click(300, 0)
    page.keyboard.press("m")
    click.move(100, 170)
    expect(page.locator("[data-ghost=snapped]")).to_have_count(1)
    expect(page.locator("[data-ghost=snapped] path")).to_have_count(0)  # no arrow in the ghost
    click(100, 170)
    (marker,) = [s for s in _shapes(page) if s["kind"] == "marker"]
    assert marker["angle"] % 90 == 45
    expect(page.locator("[data-shape=marker] rect")).to_have_count(1)
    expect(page.locator("[data-shape=marker] path")).to_have_count(0)  # nor in the drawn marker


def test_the_next_part_of_a_polyline_and_an_arc_follows_the_pointer_before_the_click(
    page, context, live_server
):
    click = _editor(page, context, live_server)
    page.get_by_role("button", name="Polyline", exact=True).click()
    click(50, 50)
    click.move(150, 80)
    path = page.locator("[data-preview-shape=polyline]")
    expect(path).to_have_count(1)
    first = path.get_attribute("d")
    click.move(200, 120)
    assert path.get_attribute("d") != first  # it moved with the pointer, nothing was clicked
    assert len(_shapes(page)) == 0
    page.keyboard.press("Escape")
    page.keyboard.press("a")
    click(50, 200)
    click(100, 150)
    click.move(150, 200)
    expect(page.locator("[data-preview-shape=arc]")).to_have_count(1)
    assert "A" in page.locator("[data-preview-shape=arc]").get_attribute(
        "d"
    )  # a curve, not a chord


def test_right_click_and_backspace_take_the_last_point_back_and_a_bare_right_click_is_left_alone(
    page, context, live_server
):
    click = _editor(page, context, live_server)
    page.get_by_role("button", name="Polyline", exact=True).click()
    for point in ((50, 50), (100, 50), (100, 100)):
        click(*point)
    click.move(150, 150)
    path = page.locator("[data-preview-shape=polyline]")
    assert path.get_attribute("d").count("L") == 3  # two points, three with the pointer
    page.mouse.click(*click.at(150, 150), button="right")
    assert path.get_attribute("d").count("L") == 2
    page.keyboard.press("Backspace")
    assert path.get_attribute("d").count("L") == 1
    page.keyboard.press("Backspace")
    expect(page.locator("[data-preview-shape]")).to_have_count(0)
    assert len(_shapes(page)) == 0
    # with nothing being drawn the page leaves the right click to the browser
    prevented = page.evaluate(
        """() => !document.querySelector('[data-canvas]').dispatchEvent(
          new MouseEvent('contextmenu', { bubbles: true, cancelable: true }))"""
    )
    assert prevented is False


def test_the_editors_marker_snap_is_the_pythons_on_every_case(host_page, live_server):
    cases = json.loads((FIXTURES / "marker_snap.json").read_text("utf-8"))["cases"]
    host_page.add_script_tag(url=f"{live_server.url}/static/js/rescue_tile_geom.js")
    wrong = host_page.evaluate(
        """(cases) => cases.filter((c) => {
          const got = window.RCJTileGeom.snapMarker(c.shapes, c.pointer);
          if (!c.expect || !got) return (got === null) !== (c.expect === null);
          return got.angle !== c.expect.angle || got.side !== c.expect.side
            || Math.abs(got.point[0] - c.expect.point[0]) > 0.01
            || Math.abs(got.point[1] - c.expect.point[1]) > 0.01;
        }).map((c) => c.name)""",
        cases,
    )
    assert wrong == []


def test_the_problems_list_follows_the_role_of_the_tile(page, context, live_server):
    click = _editor(page, context, live_server)
    page.keyboard.press("l")
    click(0, 150)
    click(300, 150)
    expect(page.locator("[data-problems] li")).to_have_count(0)
    page.get_by_role("button", name="Start", exact=True).click()
    expect(page.locator("[data-problems]")).to_contain_text("exactly one connection")
    page.get_by_role("button", name="Normal", exact=True).click()
    expect(page.locator("[data-problems] li")).to_have_count(0)


def test_ticking_tiles_shows_the_bulk_bar_and_set_rule_sets_replaces_them(
    page, context, live_server
):
    _sign_in(context, live_server)
    library.load_bundled()
    first, second, untouched = RescueTileDesign.objects.all()[:3]
    page.goto(reverse("rescue_tiles:library"))
    bar = page.locator("[data-bulk-bar=tiles]")
    expect(bar).to_be_hidden()
    page.get_by_label(f"Tick {first.name}", exact=True).check()
    page.get_by_label(f"Tick {second.name}", exact=True).check()
    expect(bar).to_be_visible()
    expect(bar.locator("[data-bulk-count]")).to_have_text("2 selected")
    bar.get_by_role("button", name="Set rule sets").click()
    dialog = page.locator("#tiles-rule-sets")
    expect(dialog).to_be_visible()
    open_picklist(dialog, 'input[name="rule_sets"]')
    dialog.get_by_label("Rescue Line Entry 2026").check()
    dialog.get_by_role("heading").click()  # closes the open list
    dialog.get_by_text("Replace", exact=True).click()
    dialog.get_by_role("button", name="Set rule sets").click()
    page.wait_for_url("**/rescue-line-tiles/")
    names = lambda tile: {r.name for r in tile.rule_sets.all()}  # noqa: E731
    assert names(first) == names(second) == {"Rescue Line Entry 2026"}
    assert names(untouched) == {"Rescue Line 2026", "Rescue Line Entry 2026"}
