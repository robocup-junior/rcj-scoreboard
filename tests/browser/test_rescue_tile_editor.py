"""The Line tile editor in a real browser: drawing with the mouse, undo, snap, the marker.

What the strokes mean (which sides they join, what a marker does) is
``rescue/tests/test_tile_connections.py``'s; here a stroke is drawn on the page and the read-out the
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
        box = canvas.bounding_box()  # the page can shift while a stroke is being drawn
        # 1 px inside the border, so a click at 0 or 300 still lands on the tile
        px = min(
            max(box["x"] + 1 + x_mm / 300 * (box["width"] - 2), box["x"] + 1),
            box["x"] + box["width"] - 1,
        )
        py = min(
            max(box["y"] + 1 + y_mm / 300 * (box["height"] - 2), box["y"] + 1),
            box["y"] + box["height"] - 1,
        )
        page.mouse.click(px, py)

    return click


def _strokes(page):
    return json.loads(page.locator("input[name=drawing]").input_value())["strokes"]


def test_a_line_drawn_from_left_to_right_joins_those_sides_and_is_saved(page, context, live_server):
    click = _editor(page, context, live_server)
    page.get_by_role("button", name="Line", exact=True).click()
    click(0, 150)
    click(300, 150)
    expect(page.locator("[data-joins]")).to_have_text("left-right")
    page.get_by_label("Name", exact=True).fill("straight")
    page.get_by_role("button", name="Save").click()
    page.wait_for_url("**/rescue-line-tiles/")
    assert RescueTileDesign.objects.get(name="straight").paths == {"left": "right", "right": "left"}


def test_undo_takes_the_last_stroke_back(page, context, live_server):
    click = _editor(page, context, live_server)
    page.keyboard.press("l")
    click(0, 150)
    click(300, 150)
    expect(page.locator("[data-stroke]")).to_have_count(1)
    page.get_by_role("button", name="Undo").click()
    expect(page.locator("[data-stroke]")).to_have_count(0)
    expect(page.locator("[data-joins]")).to_have_text("none")
    page.get_by_role("button", name="Redo").click()
    expect(page.locator("[data-joins]")).to_have_text("left-right")


def test_points_snap_to_the_10_mm_grid_until_snap_is_switched_off(page, context, live_server):
    click = _editor(page, context, live_server)
    page.keyboard.press("l")
    click(33, 152)
    click(97, 148)
    assert _strokes(page)[0]["points"] == [[30, 150], [100, 150]]
    page.get_by_label("Snap to 10 mm").uncheck()
    click(33, 40)
    click(97, 40)
    points = _strokes(page)[1]["points"]
    assert points[0][0] % 10 != 0 or points[1][0] % 10 != 0


def test_a_green_marker_beside_an_intersection_branch_changes_where_it_leads(
    page, context, live_server
):
    click = _editor(page, context, live_server)
    page.keyboard.press("l")
    click(0, 150)
    click(300, 150)
    click(150, 0)
    click(150, 300)
    expect(page.locator("[data-joins]")).to_have_text("left-right, top-bottom")
    page.keyboard.press("m")
    click(110, 130)
    expect(page.locator("[data-joins]")).to_contain_text("left → top")
    assert _strokes(page)[-1] == {"kind": "marker", "points": [[110, 130]], "angle": 0}
