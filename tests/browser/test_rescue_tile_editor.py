"""The Line tile editor in a real browser: drawing with the mouse, the edge point dots, undo, snap,
colours, the role.

What the shapes mean (which edge points they give, what joins, what a marker does) is
``rescue/tests/test_tile_connections.py``'s; here a shape is drawn on the page and the read-out the
server gives back is read.
"""

import json

from django.conf import settings
from django.test import Client
from django.urls import reverse
from playwright.sync_api import expect

from core.tests.factories import UserFactory
from rescue.models import RescueTileDesign


def _editor(page, context, live_server):
    client = Client()
    client.force_login(UserFactory(is_superuser=True, is_staff=True))
    cookie = client.cookies[settings.SESSION_COOKIE_NAME]
    context.add_cookies([{"name": cookie.key, "value": cookie.value, "url": live_server.url}])
    page.set_viewport_size({"width": 1280, "height": 1400})  # the whole tile in view: no scrolling
    page.goto(reverse("rescue_tiles:library_new"))
    canvas = page.locator("[data-canvas]")

    def click(x_mm, y_mm):
        box = canvas.bounding_box()  # the page can shift while a shape is being drawn
        # the canvas shows 12 mm of margin round the 300 mm tile (viewBox -12 to 312)
        px = box["x"] + (x_mm + 12) / 324 * box["width"]
        py = box["y"] + (y_mm + 12) / 324 * box["height"]
        page.mouse.click(px, py)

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
    page.get_by_label("Snap to 10 mm").uncheck()
    click(33, 40)
    click(97, 40)
    points = _shapes(page)[1]["points"]
    assert points[0][0] % 10 != 0 or points[1][0] % 10 != 0


def test_a_point_near_the_border_snaps_onto_it_so_the_line_reaches_the_edge(
    page, context, live_server
):
    click = _editor(page, context, live_server)
    page.get_by_label("Snap to 10 mm").uncheck()
    page.keyboard.press("l")
    click(2, 120)
    click(298, 120)
    assert _shapes(page)[0]["points"] == [[0, 120], [300, 120]]
    expect(page.locator("[data-edge]")).to_have_count(2)


def test_a_filled_area_takes_the_picked_colour_and_a_green_marker_is_stored_green(
    page, context, live_server
):
    click = _editor(page, context, live_server)
    page.get_by_role("button", name="Red", exact=True).click()
    page.get_by_role("button", name="Filled area").click()
    click(100, 100)
    click(200, 100)
    click(200, 200)
    page.keyboard.press("Enter")
    expect(page.locator("[data-shape=area]")).to_have_count(1)
    assert _shapes(page)[0]["colour"] == "#d62828"
    page.keyboard.press("m")
    click(40, 120)
    assert _shapes(page)[-1] == {
        "kind": "marker",
        "colour": "#00a551",
        "points": [[40, 120]],
        "angle": 0,
    }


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
