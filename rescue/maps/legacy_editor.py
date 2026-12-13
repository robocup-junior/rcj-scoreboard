"""Bridge between a Maze map document (:mod:`rescue.maps.format`) and the CMS-shaped JSON the old
Maze judge screen and the scoresheet PNG speak.

INTERNAL, TEMPORARY: delete when the new Maze judge screen (S12) lands. Nothing else may learn this
shape. The Line map has no such bridge: its judge code reads the document through
:mod:`rescue.maps.model`.

* :func:`to_editor` turns a Maze document into the editor's JSON (a lattice of cells). A victim is a
  tile edge whose marker is the **element type id** (``"None"``: no victim); no marker is named here.
  ``victimInfo`` (read only) gives the judge screen each victim's name, type and state. Which tiles
  are linear comes from :func:`rescue.maps.maze_linear.analyse` (the effects of the embedded types).
  A tile flag is an element of the type with that id (a stair is the flag ``steps``); a floor change
  is ``changeFloorTo``.
"""

from __future__ import annotations

from rescue.judge.rows import maze_victims
from rescue.maps import maze_linear
from rescue.maps import model as map_model

#: Directions the editor writes -> the document's sides, and back.
SIDE = {"top": "north", "right": "east", "bottom": "south", "left": "west"}
CMS_SIDE = {side: cms for cms, side in SIDE.items()}
EDGES = tuple(SIDE)
#: The yes/no fields of a Maze tile cell: each is an element type of the same id.
TILE_FLAGS = ("checkpoint", "black", "speedbump", "blue", "red", "ramp", "steps")
#: The flag of a type whose id differs from the old editor's name for it.
FLAG_OF = {"stair": "steps"}
RING_KEYS = ("ring1", "ring2", "ring3", "ring4", "ring5")
NO_VICTIM = "None"


def lattice_key(tile_key: str) -> str:
    """The editor's cell key (``"2x+1,2y+1,z"``) of a document tile key (``"x,y,z"``)."""
    x, y, z = (int(part) for part in tile_key.split(","))
    return f"{2 * x + 1},{2 * y + 1},{z}"


def editor_definition(map_row) -> dict:
    """The editor JSON of a ``RescueMap`` row (an empty map of its size when it holds no document)."""
    return to_editor(map_model.load(map_row))


# --- document -> editor ---------------------------------------------------------------------


def to_editor(doc: dict) -> dict:
    """The CMS-shaped JSON of the Maze map ``doc``."""
    return _maze_editor(doc)


def _head(doc: dict) -> dict:
    size = doc["size"]
    return {
        "name": doc["name"],
        "width": size["width"],
        "length": size["length"],
        "height": size["floors"],
        "finished": doc["finished"],
    }


def _empty_tile(floor) -> dict:
    return {
        **dict.fromkeys(TILE_FLAGS, False),
        "victims": dict.fromkeys(EDGES, NO_VICTIM),
        "cognitiveTargets": dict.fromkeys(EDGES),
        "changeFloorTo": floor,
    }


def _maze_editor(doc: dict) -> dict:
    width, length, floors = map_model.size(doc)
    types = map_model.types(doc)
    changes = map_model.floor_links(doc)
    holes = map_model.holes(doc)
    cells, tiles = {}, {}
    for z in range(floors):
        for y in range(length):
            for x in range(width):
                if (x, y) in holes:
                    continue
                tile = _empty_tile(changes.get((x, y, z)))
                tiles[x, y, z] = tile
                cells[f"{2 * x + 1},{2 * y + 1},{z}"] = {
                    "isTile": True,
                    "isWall": False,
                    "tile": tile,
                }
        wall = {"isTile": False, "isWall": True, "halfWall": 0}
        for x in range(width):
            cells[f"{2 * x + 1},0,{z}"] = dict(wall)
            cells[f"{2 * x + 1},{2 * length},{z}"] = dict(wall)
        for y in range(length):
            cells[f"0,{2 * y + 1},{z}"] = dict(wall)
            cells[f"{2 * width},{2 * y + 1},{z}"] = dict(wall)
        for hx, hy in holes:  # the border runs along the holes
            for dx, dy in ((0, -1), (1, 0), (-1, 0), (0, 1)):
                if (
                    0 <= hx + dx < width
                    and 0 <= hy + dy < length
                    and (hx + dx, hy + dy) not in holes
                ):
                    cells[f"{2 * hx + 1 + dx},{2 * hy + 1 + dy},{z}"] = dict(wall)
    for w in doc["walls"]:
        x, y, z = w["x"], w["y"], w["z"]
        key = f"{2 * x + 1},{2 * y},{z}" if w["side"] == "north" else f"{2 * x},{2 * y + 1},{z}"
        cells[key] = {"isTile": False, "isWall": True, "halfWall": 0}
    extra = []
    for e in doc["elements"]:
        tile = tiles.get(tuple(e["tile"]))
        element_type = types[e["type"]]
        edge = CMS_SIDE.get(e.get("wall"))
        flag = FLAG_OF.get(e["type"], e["type"])
        if edge:
            tile["victims"][edge] = e["type"]
            rings = e["attrs"].get("rings")
            if isinstance(rings, list) and len(rings) == len(RING_KEYS):
                tile["cognitiveTargets"][edge] = {"rings": dict(zip(RING_KEYS, rings, strict=True))}
        elif flag in TILE_FLAGS and element_type["placement"] in ("icon", "fill"):
            tile[flag] = True
        elif e["type"] != "floor_change":
            extra.append(
                {
                    "id": e["id"],
                    "type": e["type"],
                    "tile": lattice_key(map_model.tile_key(e["tile"])),
                }
            )
    start = doc["start"]
    lattice = {
        **_head(doc),
        "leagueType": doc["league_type"],
        "startTile": {"x": 2 * start["x"] + 1, "y": 2 * start["y"] + 1, "z": start["z"]}
        if start
        else {"x": 0, "y": 0, "z": 0},
        "cells": cells,
        "elements": extra,
    }
    linear = maze_linear.analyse(doc).linear
    for key, cell in cells.items():
        if cell.get("isTile"):
            x, y, z = (int(part) for part in key.split(","))
            cell["isLinear"] = f"{(x - 1) // 2},{(y - 1) // 2},{z}" in linear
    _victim_info(doc, tiles)
    return lattice


def _victim_info(doc, tiles) -> None:
    """``victimInfo[edge] = {name, type, state}`` on each tile that has a victim (read only: the old
    judge screen shows them; the editors ignore it and :func:`from_editor` never reads it)."""
    for row in maze_victims(doc):
        tile = tiles[tuple(int(p) for p in row["tile"].split(","))]
        tile.setdefault("victimInfo", {})[CMS_SIDE[row["wall"]]] = {
            "name": row["name"],
            "type": row["values"].get("type", "other"),
            "state": row["state"],
        }
