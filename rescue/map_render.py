"""Server-side Rescue map -> image rendering.

The map editor's PNG export (``static/js/rescue_map_editor.js``'s
``downloadPng()`` / ``static/js/rescue_maze_map_editor.js``'s
``downloadPng()``) only runs in a browser canvas. The stage-wide PDF
scoresheet export (``rescue.views.RescueStageMapsPdfView``) needs the same
rendering server-side with no browser involved, so this module ports both
canvas algorithms to Pillow, pixel-metric-for-pixel-metric (same cell
sizes, colors, wall thickness) where practical.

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

from rescue.forms import normalize_line_map_definition, normalize_maze_map_definition

_LINE_TILE_DIR = Path(settings.BASE_DIR) / "static" / "images" / "rescue" / "line" / "tiles"

# rescue_map_editor.js downloadPng(): const cellSize = 64;
_LINE_CELL_PX = 64
_LINE_GRID_COLOR = (229, 231, 235)  # ctx.strokeStyle = "#e5e7eb"

# rescue_maze_map_editor.js downloadPng(): wallPx = 8; tilePx = 40;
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
    same way when ``img.decode()`` fails (rescue_map_editor.js:1607)."""
    path = _LINE_TILE_DIR / (filename or "tile-0.png")
    if not path.is_file():
        return None
    try:
        with Image.open(path) as img:
            return img.convert("RGBA")
    except OSError:
        return None


def render_line_map_png(map_):
    """Render floor 0 of a Rescue Line ``RescueMap`` to a flattened RGB
    image. Ports ``rescue_map_editor.js``'s ``downloadPng()``
    (grid + rotated tile images + CP/S/R labels) to Pillow."""
    definition = normalize_line_map_definition(map_.definition or {}, instance=map_)
    width, length = definition["width"], definition["length"]
    cell = _LINE_CELL_PX
    img = Image.new("RGB", (width * cell, length * cell), _BG)
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=12)
    start, restart = definition["startTile"], definition["startTile2"]
    for y in range(length):
        for x in range(width):
            x0, y0 = x * cell, y * cell
            draw.rectangle([x0, y0, x0 + cell, y0 + cell], outline=_LINE_GRID_COLOR)
            tile = definition["tiles"].get(f"{x},{y},0")
            if not tile:
                continue
            tile_img = _tile_image(tile["tileType"]["image"])
            if tile_img is not None:
                inset = cell - 6
                oriented = tile_img.resize((inset, inset)).rotate(
                    -(tile.get("rot") or 0), resample=Image.Resampling.BICUBIC
                )
                img.paste(oriented, (x0 + 3, y0 + 3), oriented)
            if tile.get("checkPoint"):
                draw.text((x0 + 4, y0 + 2), "CP", fill=_TEXT_COLOR, font=font)
            if start["x"] == x and start["y"] == y and start["z"] == 0:
                draw.text((x0 + 4, y0 + 17), "S", fill=_TEXT_COLOR, font=font)
            if restart["x"] == x and restart["y"] == y and restart["z"] == 0:
                draw.text((x0 + 4, y0 + 32), "R", fill=_TEXT_COLOR, font=font)
    return img


def render_maze_map_png(map_):
    """Render floor 0 of a Rescue Maze ``RescueMap`` to a flattened RGB
    image. Ports ``rescue_maze_map_editor.js``'s ``downloadPng()`` (cell
    grid + wall strips + CP/S labels) to Pillow."""
    definition = normalize_maze_map_definition(map_.definition or {}, instance=map_)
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
            if tile and tile.get("black"):
                color = _MAZE_CELL_COLORS["black"]
            elif tile and tile.get("blue"):
                color = _MAZE_CELL_COLORS["blue"]
            elif tile and tile.get("red"):
                color = _MAZE_CELL_COLORS["red"]
            else:
                color = _MAZE_EMPTY_COLOR
            draw.rectangle(
                [px, py, px + tile_px, py + tile_px], fill=color, outline=_MAZE_BORDER_COLOR
            )
            if tile and tile.get("checkpoint"):
                draw.text((px + 2, py + 1), "CP", fill=_TEXT_COLOR, font=font)
            if start["x"] == gx and start["y"] == gy and start["z"] == 0:
                draw.text((px + 2, py + tile_px - 11), "S", fill=_TEXT_COLOR, font=font)
            for dx, dy, side in (
                (gx, gy - 1, "top"),
                (gx + 1, gy, "right"),
                (gx, gy + 1, "bottom"),
                (gx - 1, gy, "left"),
            ):
                wall_cell = cell_at(dx, dy)
                if not (wall_cell and wall_cell.get("isWall")):
                    continue
                if side == "top":
                    box = [px - wall, py - wall, px + tile_px + wall, py]
                elif side == "bottom":
                    box = [px - wall, py + tile_px, px + tile_px + wall, py + tile_px + wall]
                elif side == "left":
                    box = [px - wall, py - wall, px, py + tile_px + wall]
                else:
                    box = [px + tile_px, py - wall, px + tile_px + wall, py + tile_px + wall]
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
