"""Helpers the map builders' browser tests share: both pages run one editor (an SVG map, ``.med-svg``;
the page's editor is ``window.rcjEditor``). Places on the map are given in tile units: ``(1.5, 0.5)``
is the middle of the second tile of the first row; ``(1, 1)`` is the grid point where four tiles
meet."""

from rescue.models import RescueMap
from rescue.tests.views_helpers import _map_editor_url


def open_editor(page, stage, map_):
    page.set_viewport_size({"width": 1500, "height": 1100})
    page.goto(_map_editor_url(stage.league.tournament, stage.league, stage, map_))
    page.wait_for_selector(".med-svg")
    page.evaluate("rcjEditor.view.fit()")  # a known scale before the first mouse move


def at(page, x, y):
    """The page point of the place ``(x, y)`` in tile units."""
    return page.evaluate("([x, y]) => rcjEditor.view.clientAt(x, y)", [x, y])


def move(page, x, y):
    p = at(page, x, y)
    page.mouse.move(p["x"], p["y"])


def click(page, x, y, *, shift=False):
    if shift:
        page.keyboard.down("Shift")
    move(page, x, y)
    page.mouse.down()
    page.mouse.up()
    if shift:
        page.keyboard.up("Shift")


def drag(page, start, end, *, shift=False, steps=14):
    """Press at ``start``, move along to ``end`` and let go, like a hand does."""
    if shift:
        page.keyboard.down("Shift")
    move(page, *start)
    page.mouse.down()
    b = at(page, *end)
    page.mouse.move(b["x"], b["y"], steps=steps)
    page.mouse.up()
    if shift:
        page.keyboard.up("Shift")


def tool(page, name):
    page.locator(f'[data-tool="{name}"]').click()


def doc(page):
    """The document on screen."""
    return page.evaluate("rcjEditor.doc")


def walls(page):
    return sorted((w["x"], w["y"], w["z"], w["side"]) for w in doc(page)["walls"])


def elements(page, type_id=None):
    found = doc(page)["elements"]
    return [e for e in found if type_id is None or e["type"] == type_id]


def arm(page, type_id):
    page.locator(f'.med-palette [data-arm="{type_id}"]').click()


def saved_document(map_):
    return RescueMap.objects.get(pk=map_.pk).definition
