"""Server-side Rescue map -> image rendering.

The map builders' PNG export (``static/js/rescue_map_builder.js``'s ``downloadPng()``) only runs in
a browser canvas. The stage-wide PDF scoresheet export (``rescue.views.maps.RescueStageMapsPdfView``)
needs the same rendering server-side with no browser involved, so this module draws the maps with
Pillow: a Line map from its document (pictures and drawn designs), a Maze map as the old canvas did.

Only floor 0 (ground floor) of a multi-floor map is rendered. The CMS's
own ``generateScoreSheetsFromMaps`` variant (source:
``rcj-rescue-cms-1/helper/scoreSheetPDFLine2.js:58-96``) is one page per
*map*, not one page per floor either -- multi-floor scoresheet pages are
out of scope here (see ``RescueStageMapsPdfView``'s docstring).
"""

from __future__ import annotations

import functools
from pathlib import Path

from django.conf import settings
from PIL import Image, ImageDraw, ImageFont

from rescue.elements.schema import effect
from rescue.maps import model as map_model
from rescue.maps.legacy_editor import editor_definition
from rescue.maps.tile_library import drawing

_LINE_TILE_DIR = Path(settings.BASE_DIR) / "static" / "images" / "rescue" / "line" / "tiles"

# The Line builder's PNG export: 64 px a tile, a light grid, the zone's walls 6 px thick.
_LINE_CELL_PX = 64
_LINE_GRID_COLOR = (229, 231, 235)
_LINE_WALL_COLOR = (15, 23, 42)
_LINE_WALL_PX = 6
_MARKER_GREEN = (0, 165, 81, 255)  # drawing.MARKER_GREEN

# rescue_map_builder.js downloadPng(): wallPx = 8; tilePx = 40;
_MAZE_WALL_PX = 8
_MAZE_TILE_PX = 40
_MAZE_BORDER_COLOR = (148, 163, 184)  # ctx.strokeStyle = "#94a3b8"
_MAZE_WALL_COLOR = (15, 23, 42)  # ctx.fillStyle = "#0f172a" (wall strips)
_MAZE_EMPTY_COLOR = (248, 250, 252)  # "#f8fafc"
_MAZE_CELL_COLORS = {
    "black": (15, 23, 42),  # "#0f172a"
    "blue": (191, 219, 254),  # "#bfdbfe"
    "red": (254, 202, 202),  # "#fecaca"
}

_TEXT_COLOR = (17, 24, 39)  # ctx.fillStyle = "#111827"
_BG = (255, 255, 255)


@functools.lru_cache(maxsize=256)
def _tile_image(filename):
    """Load+cache one Line tile PNG asset. Returns ``None`` for a missing
    or unreadable asset so a bad/legacy tile name degrades to a blank cell
    instead of raising -- the editor's own canvas renderer degrades the
    same way when ``img.decode()`` fails."""
    path = _LINE_TILE_DIR / (filename or "tile-0.png")
    if not path.is_file():
        return None
    try:
        with Image.open(path) as img:
            return img.convert("RGBA")
    except OSError:
        return None


def _drawn_tile(strokes, size):
    """The black strokes (and green markers) of a drawn design on a white ``size`` px square, drawn
    at four times the size and scaled down for smooth edges."""
    big = size * 4
    scale = big / drawing.SIZE_MM
    img = Image.new("RGBA", (big, big), (255, 255, 255, 255))
    draw = ImageDraw.Draw(img)
    half = drawing.MARKER_MM / 2
    for s in strokes:
        if s["kind"] == drawing.MARKER:
            (x, y), *_ = s["points"]
            box = [(x - half) * scale, (y - half) * scale, (x + half) * scale, (y + half) * scale]
            draw.rectangle(box, fill=_MARKER_GREEN)
            continue
        points = [(x * scale, y * scale) for x, y in drawing.flatten(s)]
        width = max(1, round(s["width"] * scale))
        draw.line(points, fill=(0, 0, 0, 255), width=width, joint="curve")
        for px, py in (points[0], points[-1]):  # round caps
            draw.ellipse(
                [px - width / 2, py - width / 2, px + width / 2, py + width / 2],
                fill=(0, 0, 0, 255),
            )
    return img.resize((size, size), Image.Resampling.LANCZOS)


def _design_image(design, size):
    """The picture of an embedded design at ``size`` px: its file, or its strokes drawn; None for a
    design with neither (a missing picture)."""
    if design.get("shapes"):
        return _drawn_tile(design["shapes"], size)
    tile = _tile_image(design.get("image"))
    return None if tile is None else tile.resize((size, size))


def render_line_map_png(map_):
    """Render floor 0 of a Rescue Line ``RescueMap`` to a flattened RGB image: the grid, each tile's
    design (a picture or a drawing) turned as placed, the evacuation zone's walls and the CP / S / R
    labels."""
    doc = map_model.load(map_)
    width, length = doc["size"]["width"], doc["size"]["length"]
    cell = _LINE_CELL_PX
    img = Image.new("RGB", (width * cell, length * cell), _BG)
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=12)
    designs = doc["tile_set"]["designs"]
    types = map_model.types(doc)
    checkpoints = {
        tuple(e["tile"]) for e in doc["elements"] if effect(types[e["type"]], "ends_stretch")
    }
    start, restart = doc["start"], doc["start2"]
    for y in range(length):
        for x in range(width):
            x0, y0 = x * cell, y * cell
            draw.rectangle([x0, y0, x0 + cell, y0 + cell], outline=_LINE_GRID_COLOR)
    for tile in doc["tiles"]:
        if tile["z"] != 0:
            continue
        x0, y0 = tile["x"] * cell, tile["y"] * cell
        picture = _design_image(designs[tile["design"]], cell - 6)
        if picture is not None:
            if tile["mirror"]:  # left to right first, then turned
                picture = picture.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            oriented = picture.rotate(-tile["rotation"], resample=Image.Resampling.BICUBIC)
            img.paste(oriented, (x0 + 3, y0 + 3), oriented.convert("RGBA"))
        if (tile["x"], tile["y"], 0) in checkpoints:
            draw.text((x0 + 4, y0 + 2), "CP", fill=_TEXT_COLOR, font=font)
        if start and (start["x"], start["y"], start["z"]) == (tile["x"], tile["y"], 0):
            draw.text((x0 + 4, y0 + 17), "S", fill=_TEXT_COLOR, font=font)
        if restart and (restart["x"], restart["y"], restart["z"]) == (tile["x"], tile["y"], 0):
            draw.text((x0 + 4, y0 + 32), "R", fill=_TEXT_COLOR, font=font)
    for wall in doc["walls"]:
        if wall["z"] != 0:
            continue
        x0, y0 = wall["x"] * cell, wall["y"] * cell
        ends = (
            [(x0, y0), (x0 + cell, y0)] if wall["side"] == "north" else [(x0, y0), (x0, y0 + cell)]
        )
        draw.line(ends, fill=_LINE_WALL_COLOR, width=_LINE_WALL_PX)
    return img


def render_maze_map_png(map_):
    """Render floor 0 of a Rescue Maze ``RescueMap`` to a flattened RGB
    image. Ports ``rescue_map_builder.js``'s ``downloadPng()`` (cell
    grid + wall strips + CP/S labels) to Pillow."""
    definition = editor_definition(map_)
    width, length = definition["width"], definition["length"]
    wall, tile_px = _MAZE_WALL_PX, _MAZE_TILE_PX
    total_w = width * tile_px + (width + 1) * wall
    total_h = length * tile_px + (length + 1) * wall
    img = Image.new("RGB", (total_w, total_h), _BG)
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=9)
    cells = definition["cells"]
    start = definition["startTile"]

    def cell_at(gx, gy):
        return cells.get(f"{gx},{gy},0")

    for ty in range(length):
        for tx in range(width):
            gx, gy = tx * 2 + 1, ty * 2 + 1
            px = wall + tx * (tile_px + wall)
            py = wall + ty * (tile_px + wall)
            cell = cell_at(gx, gy)
            tile = cell.get("tile") if cell else None
            color = next(
                (c for key, c in _MAZE_CELL_COLORS.items() if tile and tile.get(key)),
                _MAZE_EMPTY_COLOR,
            )
            draw.rectangle(
                [px, py, px + tile_px, py + tile_px], fill=color, outline=_MAZE_BORDER_COLOR
            )
            if tile and tile.get("checkpoint"):
                draw.text((px + 2, py + 1), "CP", fill=_TEXT_COLOR, font=font)
            if start["x"] == gx and start["y"] == gy and start["z"] == 0:
                draw.text((px + 2, py + tile_px - 11), "S", fill=_TEXT_COLOR, font=font)
            for dx, dy, box in (
                (gx, gy - 1, [px - wall, py - wall, px + tile_px + wall, py]),
                (gx + 1, gy, [px + tile_px, py - wall, px + tile_px + wall, py + tile_px + wall]),
                (gx, gy + 1, [px - wall, py + tile_px, px + tile_px + wall, py + tile_px + wall]),
                (gx - 1, gy, [px - wall, py - wall, px, py + tile_px + wall]),
            ):
                wall_cell = cell_at(dx, dy)
                if wall_cell and wall_cell.get("isWall"):
                    draw.rectangle(box, fill=_MAZE_WALL_COLOR)
    return img


_HEADER_HEIGHT = 56
_HEADER_PAD = 12
_HEADER_MIN_WIDTH = 260


def compose_scoresheet_page(body, map_, stage):
    """Stack a header strip (map / league / tournament identity) above
    ``body`` and return one flattened RGB scoresheet page.

    Mirrors the per-page header ``helper/scoreSheetPDFLine2.js`` embeds
    (team name / round / deadline) -- "round"/"deadline" don't apply here
    since this is the run-less map catalogue export
    (``generateScoreSheetsFromMaps``, not a per-run booklet), so only the
    map/league/tournament identity lines are kept.
    """
    title_font = ImageFont.load_default(size=18)
    sub_font = ImageFont.load_default(size=13)
    page_w = max(body.width, _HEADER_MIN_WIDTH) + 2 * _HEADER_PAD
    page = Image.new("RGB", (page_w, body.height + _HEADER_HEIGHT), _BG)
    draw = ImageDraw.Draw(page)
    draw.text((_HEADER_PAD, 8), map_.name, fill=_TEXT_COLOR, font=title_font)
    draw.text(
        (_HEADER_PAD, 32),
        f"{stage.league.tournament.name} \u00b7 {stage.league.abbrev} \u00b7 {stage.name}",
        fill=_TEXT_COLOR,
        font=sub_font,
    )
    page.paste(body, ((page_w - body.width) // 2, _HEADER_HEIGHT))
    return page
