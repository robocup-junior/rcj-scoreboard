"""Bridge between a Maze map document (:mod:`rescue.maps.format`) and the CMS-shaped JSON the old
Maze judge screen and the scoresheet PNG speak.

INTERNAL, TEMPORARY: delete when the new Maze judge screen lands. Nothing else may learn this
shape. The Line map has no such bridge: its judge code reads the document through
:mod:`rescue.maps.model`.

* :func:`to_editor` turns a Maze document into the editor's JSON (a lattice of cells). A victim is a
  tile edge whose marker is the **element type id** (``"None"``: no victim); no marker is named here.
  ``victimInfo`` (read only) gives the judge screen each victim's name, type and state. Which tiles
  are linear comes from :func:`rescue.maps.maze_linear.analyse` (the effects of the embedded types).
  A tile flag the rules read is how many elements of the tile feed that input (their type's link,
  never its id); a floor change is ``changeFloorTo``.
"""

from __future__ import annotations

from rescue.judge.rows import maze_victims
from rescue.maps import grid, maze_linear
from rescue.maps import model as map_model

#: Directions the editor writes -> the document's sides, and back.
SIDE = {"top": "north", "right": "east", "bottom": "south", "left": "west"}
CMS_SIDE = {side: cms for cms, side in SIDE.items()}
EDGES = tuple(SIDE)
#: The fields of a Maze tile cell a judge taps, by the rule input that fills them.
INPUT_FLAGS = {f"in_{f}": f for f in ("checkpoint", "speedbump", "blue", "ramp", "steps")}
#: The fields of a Maze tile cell that only show what is there: an element type of the same id.
SHOWN_FLAGS = ("start", "black", "red")
VICTIMS_INPUT = "in_victims"
RING_KEYS = ("ring1", "ring2", "ring3", "ring4", "ring5")
NO_VICTIM = "None"


def lattice_key(spot) -> str:
    """The editor's cell key (``"2x+1,2y+1,z"``) of a document's tile."""
    return grid.tile_key(maze_linear.lattice_tile(spot))


def editor_definition(map_row) -> dict:
    """The editor JSON of a ``RescueMap`` row (an empty map of its size when it holds no document)."""
    return to_editor(map_model.load(map_row))


# --- document -> editor ---------------------------------------------------------------------


def to_editor(doc: dict) -> dict:
    """The CMS-shaped JSON of the Maze map ``doc``."""
    types = map_model.types(doc)
    changes = grid.floor_links(doc)
    tiles = {spot: _empty_tile(changes.get(spot)) for spot in grid.tiles(doc)}
    linear = maze_linear.analyse(doc).linear
    border = grid.border(doc)
    cells = {}
    for z in range(doc["size"]["floors"]):
        for spot, tile in tiles.items():
            if spot[2] == z:
                cells[lattice_key(spot)] = {
                    "isTile": True,
                    "isWall": False,
                    "tile": tile,
                    "isLinear": grid.tile_key(spot) in linear,
                }
        cells |= _wall_cells(edge for edge in border if edge[2] == z)
    cells |= _wall_cells((w["x"], w["y"], w["z"], w["side"]) for w in doc["walls"])
    extra = []
    for e in doc["elements"]:
        tile = tiles.get(tuple(e["tile"]))
        element_type = types[e["type"]]
        edge = CMS_SIDE.get(e.get("wall"))
        fed = (element_type["link"] or {}).get("input")
        if edge and fed == VICTIMS_INPUT:
            tile["victims"][edge] = e["type"]
            rings = e["attrs"].get("rings")
            if isinstance(rings, list) and len(rings) == len(RING_KEYS):
                tile["cognitiveTargets"][edge] = {"rings": dict(zip(RING_KEYS, rings, strict=True))}
        elif fed in INPUT_FLAGS:
            tile[INPUT_FLAGS[fed]] += 1
        elif e["type"] in SHOWN_FLAGS:
            tile[e["type"]] = True
        elif e["type"] != "floor_change":
            extra.append(
                {
                    "id": e["id"],
                    "type": e["type"],
                    "tile": lattice_key(e["tile"]),
                }
            )
    lattice = {
        **_head(doc),
        "leagueType": doc["league_type"],
        "cells": cells,
        "elements": extra,
    }
    _victim_info(doc, tiles)
    return lattice


def _wall_cells(edges) -> dict[str, dict]:
    return {
        grid.tile_key(maze_linear.lattice_wall(edge)): {
            "isTile": False,
            "isWall": True,
            "halfWall": 0,
        }
        for edge in edges
    }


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
        **dict.fromkeys(INPUT_FLAGS.values(), 0),
        **dict.fromkeys(SHOWN_FLAGS, False),
        "victims": dict.fromkeys(EDGES, NO_VICTIM),
        "cognitiveTargets": dict.fromkeys(EDGES),
        "changeFloorTo": floor,
    }


def _victim_info(doc, tiles) -> None:
    """``victimInfo[edge] = {name, type, state}`` on each tile that has a victim (read only: the old
    judge screen shows them)."""
    for row in maze_victims(doc):
        if row["input"] != VICTIMS_INPUT:
            continue
        tile = tiles[grid.parse_tile(row["tile"])]
        tile.setdefault("victimInfo", {})[CMS_SIDE[row["wall"]]] = {
            "name": row["name"],
            "type": row["values"].get("type", "other"),
            "state": row["state"],
        }
