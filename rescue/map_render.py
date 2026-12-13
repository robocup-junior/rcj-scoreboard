"""Server-side Rescue map -> image rendering.

The map builders' PNG button (``rescue.views.maps.RescueMapPngView``) and the stage-wide PDF
scoresheet export (``rescue.views.maps.RescueStageMapsPdfView``) need the maps as pictures with no
browser involved, so this module draws them with Pillow from the map document: a Line map (pictures
and drawn designs with their colours and areas), a Maze map (tile fills, walls, holes).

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
from rescue.maps import line_zone
from rescue.maps import model as map_model
from rescue.maps.tile_library import drawing

_LINE_TILE_DIR = Path(settings.BASE_DIR) / "static" / "images" / "rescue" / "line" / "tiles"

# The Line builder's PNG export: 64 px a tile, a light grid, the zone's walls 6 px thick.
_LINE_CELL_PX = 64
_LINE_GRID_COLOR = (229, 231, 235)
_LINE_WALL_COLOR = (15, 23, 42)
_LINE_WALL_PX = 6
_LINE_ZONE_FILL = (254, 242, 242)  # the evacuation zone, a light tint
_MARKER_GREEN = (0, 165, 81, 255)  # drawing.MARKER_GREEN

# The Maze picture: 40 px a tile, 8 px a wall.
_MAZE_WALL_PX = 8
_MAZE_TILE_PX = 40
_MAZE_BORDER_COLOR = (148, 163, 184)  # ctx.strokeStyle = "#94a3b8"
_MAZE_WALL_COLOR = (15, 23, 42)  # ctx.fillStyle = "#0f172a" (wall strips)
_MAZE_EMPTY_COLOR = (248, 250, 252)  # "#f8fafc"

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


def _rgba(colour):
    """``#rrggbb`` (or ``#rgb``) as an opaque RGBA tuple."""
    c = colour.lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), 255)


def _drawn_tile(shapes, size):
    """The shapes of a drawn design (:mod:`rescue.maps.tile_library.drawing`: lines, arcs and pens
    with their colour and width, filled areas, green markers) on a white ``size`` px square, drawn at
    four times the size and scaled down for smooth edges."""
    big = size * 4
    scale = big / drawing.SIZE_MM
    img = Image.new("RGBA", (big, big), (255, 255, 255, 255))
    draw = ImageDraw.Draw(img)
    half = drawing.MARKER_MM / 2
    for s in sorted(shapes, key=lambda s: s["kind"] != "area"):  # a fill never hides a line
        if s["kind"] == drawing.MARKER:
            (x, y), *_ = s["points"]
            box = [(x - half) * scale, (y - half) * scale, (x + half) * scale, (y + half) * scale]
            draw.rectangle(box, fill=_rgba(s["colour"]))
            continue
        colour = _rgba(s["colour"])
        points = [(x * scale, y * scale) for x, y in drawing.flatten(s)]
        width = max(1, round(s["width"] * scale))
        if s["kind"] == "area":
            draw.polygon(points, fill=colour)
            if s["width"]:
                draw.line([*points, points[0]], fill=colour, width=width, joint="curve")
            continue
        draw.line(points, fill=colour, width=width, joint="curve")
        for px, py in (points[0], points[-1]):  # round caps
            draw.ellipse(
                [px - width / 2, py - width / 2, px + width / 2, py + width / 2], fill=colour
            )
    return img.resize((size, size), Image.Resampling.LANCZOS)


def _design_image(design, size):
    """The picture of an embedded design at ``size`` px: its file, or its strokes drawn; None for a
    design with neither (a missing picture)."""
    if design.get("shapes"):
        return _drawn_tile(design["shapes"], size)
    tile = _tile_image(design.get("image"))
    return None if tile is None else tile.resize((size, size))


def render_line_map_png(doc, floor=0):
    """Render one floor (default 0) of a Rescue Line map document to a flattened RGB image: the grid,
    each tile's design (a picture or a drawing) turned as placed, the evacuation zone's walls and the
    CP / S labels, and the zone's entrance (IN) and exit (OUT)."""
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
    start = doc["start"]
    zone = line_zone.tiles(doc)
    for y in range(length):
        for x in range(width):
            x0, y0 = x * cell, y * cell
            draw.rectangle(
                [x0, y0, x0 + cell, y0 + cell],
                outline=_LINE_GRID_COLOR,
                fill=_LINE_ZONE_FILL if (x, y, floor) in zone else None,
            )
    for tile in doc["tiles"]:
        if tile["z"] != floor:
            continue
        x0, y0 = tile["x"] * cell, tile["y"] * cell
        picture = _design_image(designs[tile["design"]], cell - 6)
        if picture is not None:
            if tile["mirror"]:  # left to right first, then turned
                picture = picture.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            oriented = picture.rotate(-tile["rotation"], resample=Image.Resampling.BICUBIC)
            img.paste(oriented, (x0 + 3, y0 + 3), oriented.convert("RGBA"))
        if (tile["x"], tile["y"], floor) in checkpoints:
            draw.text((x0 + 4, y0 + 2), "CP", fill=_TEXT_COLOR, font=font)
        if start and (start["x"], start["y"], start["z"]) == (tile["x"], tile["y"], floor):
            draw.text((x0 + 4, y0 + 17), "S", fill=_TEXT_COLOR, font=font)
    for wall in doc["walls"]:
        if wall["z"] != floor:
            continue
        x0, y0 = wall["x"] * cell, wall["y"] * cell
        ends = (
            [(x0, y0), (x0 + cell, y0)] if wall["side"] == "north" else [(x0, y0), (x0, y0 + cell)]
        )
        draw.line(ends, fill=_LINE_WALL_COLOR, width=_LINE_WALL_PX)
    for name, label in ((line_zone.ENTRANCE, "IN"), (line_zone.EXIT, "OUT")):
        for mark in line_zone.marks(doc, name):
            x, y, z = mark["tile"]
            if z == floor:
                draw.text((x * cell + 4, y * cell + 32), label, fill=_TEXT_COLOR, font=font)
    return img


def render_maze_map_png(doc, floor=0):
    """Render one floor (default 0) of a Rescue Maze map document to a flattened RGB image: the tiles
    (a tile type that paints the tile in its colour), the walls on the edges and round the holes, the
    start tile, checkpoints and the initials of what sits on a tile or wall."""
    width, length = doc["size"]["width"], doc["size"]["length"]
    wall, tile_px = _MAZE_WALL_PX, _MAZE_TILE_PX
    img = Image.new(
        "RGB", (width * tile_px + (width + 1) * wall, length * tile_px + (length + 1) * wall), _BG
    )
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=9)
    types = map_model.types(doc)
    holes = map_model.holes(doc)
    start = doc["start"]
    walls = {(w["side"], w["x"], w["y"]) for w in doc["walls"] if w["z"] == floor}

    def has_wall(x, y, side):
        dx, dy = {"north": (0, -1), "south": (0, 1), "west": (-1, 0), "east": (1, 0)}[side]
        nx, ny = x + dx, y + dy
        if not (0 <= nx < width and 0 <= ny < length) or (nx, ny) in holes:
            return True
        if side in ("north", "west"):
            return (side, x, y) in walls
        return ("north" if side == "south" else "west", nx, ny) in walls

    for ty in range(length):
        for tx in range(width):
            if (tx, ty) in holes:
                continue
            px = wall + tx * (tile_px + wall)
            py = wall + ty * (tile_px + wall)
            here = [e for e in doc["elements"] if e["tile"] == [tx, ty, floor]]
            painted = next(
                (types[e["type"]] for e in here if types[e["type"]]["placement"] == "fill"), None
            )
            color = _rgba(painted["colour"])[:3] if painted else _MAZE_EMPTY_COLOR
            draw.rectangle(
                [px, py, px + tile_px, py + tile_px], fill=color, outline=_MAZE_BORDER_COLOR
            )
            labels = [
                "CP" if effect(types[e["type"]], "ends_stretch") else types[e["type"]]["name"][:2]
                for e in here
                if types[e["type"]]["placement"] != "fill"
            ]
            for n, text in enumerate(labels[:3]):
                draw.text((px + 2, py + 1 + 10 * n), text, fill=_TEXT_COLOR, font=font)
            if start and (start["x"], start["y"], start["z"]) == (tx, ty, floor):
                draw.text((px + 2, py + tile_px - 11), "S", fill=_TEXT_COLOR, font=font)
            for side, box in (
                ("north", [px - wall, py - wall, px + tile_px + wall, py]),
                ("east", [px + tile_px, py - wall, px + tile_px + wall, py + tile_px + wall]),
                ("south", [px - wall, py + tile_px, px + tile_px + wall, py + tile_px + wall]),
                ("west", [px - wall, py - wall, px, py + tile_px + wall]),
            ):
                if has_wall(tx, ty, side):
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
