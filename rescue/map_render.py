"""Server-side Rescue map -> image rendering.

The map builders' PNG button (``rescue.views.maps.RescueMapPngView``) and the stage's map PDF
(``rescue.views.maps.RescueStageMapsPdfView``, laid out by :mod:`rescue.maps.maps_pdf`) need the
maps as pictures with no browser involved, so this module draws them with Pillow from the map
document: a Line map (its tiles' drawings with their colours and areas), a Maze map (tile fills,
walls, holes).

Only the floor asked for (default 0, the ground floor) is rendered; the PDF prints floor 0.
"""

from __future__ import annotations

import io

from PIL import Image, ImageDraw, ImageFont

from rescue.elements.schema import effect, role_tiles
from rescue.maps import grid, line_zone
from rescue.maps import model as map_model
from rescue.maps.elements import LINE, MAZE
from rescue.maps.tile_library import drawing

# The Line builder's PNG export: 64 px a tile, a light grid, the zone's walls 6 px thick.
_LINE_CELL_PX = 64
_LINE_GRID_COLOR = (229, 231, 235)
_LINE_WALL_COLOR = (15, 23, 42)
_LINE_WALL_PX = 6
_LINE_ZONE_FILL = (254, 242, 242)  # the evacuation zone, a light tint

# The Maze picture: 40 px a tile, 8 px a wall.
_MAZE_WALL_PX = 8
_MAZE_TILE_PX = 40
_MAZE_BORDER_COLOR = (148, 163, 184)  # ctx.strokeStyle = "#94a3b8"
_MAZE_WALL_COLOR = (15, 23, 42)  # ctx.fillStyle = "#0f172a" (wall strips)
_MAZE_EMPTY_COLOR = (248, 250, 252)  # "#f8fafc"

_TEXT_COLOR = (17, 24, 39)  # ctx.fillStyle = "#111827"
_BG = (255, 255, 255)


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
    for s in sorted(shapes, key=lambda s: s["kind"] != "area"):  # a fill never hides a line
        if s["kind"] == drawing.MARKER:
            corners = [(x * scale, y * scale) for x, y in drawing.marker_corners(s)]
            draw.polygon(corners, fill=_rgba(s["colour"]))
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
    """The picture of an embedded design at ``size`` px: its strokes drawn; None for a design with
    none (a blank tile: a picture tile of an older map reads so)."""
    return _drawn_tile(design["shapes"], size) if design.get("shapes") else None


def render_line_map_png(doc, floor=0, detail=1):
    """Render one floor (default 0) of a Rescue Line map document to a flattened RGB image: the grid,
    each tile's drawing turned as placed, the evacuation zone's walls and the
    CP / S labels, and the zone's entrance (IN) and exit (OUT). ``detail`` multiplies every pixel size
    (a print asks for more than the 64 px a tile has on screen); a tile is ``64 * detail`` px."""
    width, length = doc["size"]["width"], doc["size"]["length"]
    k = detail
    cell = _LINE_CELL_PX * k
    img = Image.new("RGB", (width * cell, length * cell), _BG)
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=12 * k)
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
        picture = _design_image(designs[tile["design"]], cell - 6 * k)
        if picture is not None:
            if tile["mirror"]:  # left to right first, then turned
                picture = picture.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            oriented = picture.rotate(-tile["rotation"], resample=Image.Resampling.BICUBIC)
            img.paste(oriented, (x0 + 3 * k, y0 + 3 * k), oriented.convert("RGBA"))
        if (tile["x"], tile["y"], floor) in checkpoints:
            draw.text((x0 + 4 * k, y0 + 2 * k), "CP", fill=_TEXT_COLOR, font=font)
        if start and (start["x"], start["y"], start["z"]) == (tile["x"], tile["y"], floor):
            draw.text((x0 + 4 * k, y0 + 17 * k), "S", fill=_TEXT_COLOR, font=font)
    for wall in doc["walls"]:
        if wall["z"] != floor:
            continue
        x0, y0 = wall["x"] * cell, wall["y"] * cell
        ends = (
            [(x0, y0), (x0 + cell, y0)] if wall["side"] == "north" else [(x0, y0), (x0, y0 + cell)]
        )
        draw.line(ends, fill=_LINE_WALL_COLOR, width=_LINE_WALL_PX * k)
    for name, label in ((line_zone.ENTRANCE, "IN"), (line_zone.EXIT, "OUT")):
        for mark in line_zone.marks(doc, name):
            x, y, z = mark["tile"]
            if z == floor:
                draw.text((x * cell + 4 * k, y * cell + 32 * k), label, fill=_TEXT_COLOR, font=font)
    return img


def render_maze_map_png(doc, floor=0, detail=1):
    """Render one floor (default 0) of a Rescue Maze map document to a flattened RGB image: the tiles
    (a tile type that paints the tile in its colour), the walls on the edges and round the holes, the
    start tile, checkpoints and the initials of what sits on a tile or wall."""
    width, length = doc["size"]["width"], doc["size"]["length"]
    k = detail
    wall, tile_px = _MAZE_WALL_PX * k, _MAZE_TILE_PX * k
    img = Image.new(
        "RGB", (width * tile_px + (width + 1) * wall, length * tile_px + (length + 1) * wall), _BG
    )
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=9 * k)
    types = map_model.types(doc)
    starts = set(role_tiles(doc, "start"))
    walls = grid.walls(doc)

    for spot in grid.tiles(doc):
        if spot[2] == floor:
            tx, ty, _ = spot
            px = wall + tx * (tile_px + wall)
            py = wall + ty * (tile_px + wall)
            here = [e for e in doc["elements"] if tuple(e["tile"]) == spot]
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
                draw.text((px + 2 * k, py + k + 10 * k * n), text, fill=_TEXT_COLOR, font=font)
            if spot in starts:
                draw.text((px + 2 * k, py + tile_px - 11 * k), "S", fill=_TEXT_COLOR, font=font)
            for side, box in (
                ("north", [px - wall, py - wall, px + tile_px + wall, py]),
                ("east", [px + tile_px, py - wall, px + tile_px + wall, py + tile_px + wall]),
                ("south", [px - wall, py + tile_px, px + tile_px + wall, py + tile_px + wall]),
                ("west", [px - wall, py - wall, px, py + tile_px + wall]),
            ):
                if grid.edge(spot, side) in walls:
                    draw.rectangle(box, fill=_MAZE_WALL_COLOR)
    return img


#: By league: the renderer and the pixels a tile's 30 cm take in its picture at ``detail`` 1 (a Line
#: tile is its cell, a Maze tile its floor and one wall).
_LEAGUES = {
    LINE: (render_line_map_png, _LINE_CELL_PX),
    MAZE: (render_maze_map_png, _MAZE_TILE_PX + _MAZE_WALL_PX),
}


def render_map(doc, floor=0, detail=1) -> Image.Image:
    """One floor of a map document as an image, ``detail`` times the size it has on screen."""
    return _LEAGUES[doc["league"]][0](doc, floor=floor, detail=detail)


def tile_pitch(doc) -> int:
    """The pixels a tile's 30 cm take in ``render_map`` at ``detail`` 1: a print scales the image by
    this to real size."""
    return _LEAGUES[doc["league"]][1]


def floor_png(doc, floor: int) -> bytes:
    """One floor of a map document as a PNG file."""
    buffer = io.BytesIO()
    render_map(doc, floor).save(buffer, format="PNG")
    return buffer.getvalue()
