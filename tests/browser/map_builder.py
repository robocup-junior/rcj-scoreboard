"""Helpers the map builders' browser tests share: both builders draw the same grid (``.maze-tile``
cells with ``.maze-edge`` edges between them), one undo stack and one tool rail."""

from rescue.models import RescueMap
from rescue.tests.views_helpers import _map_editor_url


def open_editor(page, stage, map_):
    page.goto(_map_editor_url(stage.league.tournament, stage.league, stage, map_))


def tile(page, x, y):
    return page.locator(f'.maze-tile[data-x="{x}"][data-y="{y}"]')


def edge(page, x, y, side):
    return page.locator(f'.maze-edge[data-x="{x}"][data-y="{y}"][data-side="{side}"]')


def centre(locator):
    box = locator.bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def drag(page, start, end, *, shift=False):
    """Press on ``start``, move along to ``end`` and let go, like a hand does."""
    if shift:
        page.keyboard.down("Shift")
    page.mouse.move(*centre(start))
    page.mouse.down()
    page.mouse.move(*centre(end), steps=10)
    page.mouse.up()
    if shift:
        page.keyboard.up("Shift")


def tool(page, name):
    page.locator(f'[data-tool="{name}"]').click()


def walls_of(page):
    return page.locator(".maze-edge.is-wall:not(.is-border)")


def saved_elements(map_):
    return RescueMap.objects.get(pk=map_.pk).definition["elements"]
