"""The tile designs a Line map builder offers, as the page's data (D67, D68).

A **palette design** is what the browser places and embeds in a map's file: ``{id, name, kind, role,
image, shapes, edges, links, svg, paths, routes, labels, lost_links, library}``. ``id`` is the key the
document's ``tile_set.designs`` keeps it under (``lib-<pk>``; a stage's copy of a library tile takes
its source's pk, so a map saved before the stage had copies finds the copy under the id it embeds);
``shapes``, ``edges`` and ``links`` are the design as :mod:`rescue.maps.tile_library.connections`
reads it; ``paths`` use the document's sides (north, east, south, west); ``routes`` are the ways
through the tile the browser walks; ``labels`` are what the builder's label filter reads. A builder
in a tournament offers the stage's own tiles, the public one the site library's. A design a map file
carries that the tiles do not have (an imported map) is listed too, with ``library`` false, so its
tiles can still be drawn.

An embedded design's links are checked against the stage's rule set layout with
:func:`rescue.maps.tile_library.sets.link_attrs`; the public builder has no rule set, so every link
stays and there are no notes. A tile whose links the rules lost (``lost_links``) asks to be relinked.
"""

from __future__ import annotations

import copy
import functools
import json

from rescue.maps.tile_library import connections, drawing, library, sets, stage_tiles
from rescue.models import RescueTileDesign

SIDE = {"left": "west", "top": "north", "right": "east", "bottom": "south"}


def key_of(design: RescueTileDesign) -> str:
    return f"lib-{design.origin or design.pk}"


def document_paths(paths: dict) -> dict:
    """``{entry: exit}`` in the library's sides (left, top, ...) as the document's sides."""
    return {SIDE[a]: SIDE[b] for a, b in paths.items() if a in SIDE and b in SIDE}


def _work_out(shapes: list[dict]) -> dict:
    design = {"shapes": shapes}
    return {
        "edges": connections.design_edges(design),
        "svg": drawing.to_svg(shapes),
        "paths": document_paths(connections.design_paths(design)),
        "routes": connections.design_routes(design),
    }


def _bundled_file() -> dict:
    return json.loads(library.BUNDLED.read_text(encoding="utf-8"))


@functools.cache
def _bundled_drawings() -> frozenset[str]:
    return frozenset(
        json.dumps(drawing.canonical_shapes(tile["shapes"])) for tile in _bundled_file()["tiles"]
    )


@functools.cache
def _bundled_geometry(drawn: str) -> dict:
    return _work_out(json.loads(drawn))


def _prepared(shapes: list[dict]) -> dict | None:
    """A copy of the kept geometry of a bundled tile's drawing, None for any other. It is found by
    the canonical drawing itself, so a row or a map's design that holds it unchanged shares it, and
    an edited or a custom drawing never does."""
    drawn = json.dumps(shapes)
    return copy.deepcopy(_bundled_geometry(drawn)) if drawn in _bundled_drawings() else None


def routes_of(design: dict) -> list[dict]:
    """:func:`connections.design_routes` of a map document's design; a bundled tile's are worked out
    once per process."""
    shapes = drawing.canonical_shapes(design.get("shapes") or [])
    if found := _prepared(shapes):
        return found["routes"]
    return connections.design_routes({"shapes": shapes})


def _entry(key: str, name: str, design: dict, *, library: bool, labels=(), lost_links=()) -> dict:
    shapes = drawing.canonical_shapes(design.get("shapes", []))
    return {
        "id": key,
        "name": name,
        "kind": RescueTileDesign.Kind.DRAWING,
        "role": design.get("role", "normal"),
        "shapes": shapes,
        "links": sets.canonical_links(design.get("links", [])),
        **(_prepared(shapes) or _work_out(shapes)),
        "labels": list(labels),
        "lost_links": list(lost_links),
        "library": library,
    }


def entry(design: RescueTileDesign) -> dict:
    """The palette design of a tile row (the site library's or a stage's)."""
    return _entry(
        key_of(design),
        design.name,
        {"role": design.role, "shapes": design.shapes, "links": design.links},
        library=True,
        labels=design.labels,
        lost_links=design.lost_links,
    )


def from_document(key: str, design: dict) -> dict:
    """The palette design of one a map file carries."""
    return _entry(
        key,
        design.get("name") or key,
        {
            "role": design.get("role", "normal"),
            "shapes": design.get("shapes") or [],
            "links": design.get("links") or [],
        },
        library=False,
    )


@functools.cache
def _bundled() -> tuple[dict, ...]:
    return tuple(_read_bundled())


def bundled_designs() -> list[dict]:
    """A copy of the bundled palette entries (read and derived once per process)."""
    return [copy.deepcopy(entry) for entry in _bundled()]


def _read_bundled() -> list[dict]:
    """The committee's bundled designs as palette entries, read from the bundled file without the
    database: what the public builder offers when the site library was never loaded, so its Line
    palette is never empty. Their ids are ``bundled-<id>`` (the shipped file's stable id, D91)."""
    data = _bundled_file()
    found = []
    for tile in data["tiles"]:
        design = {
            "role": tile.get("role", "normal"),
            "shapes": tile["shapes"],
            "links": tile["links"],
        }
        found.append(
            _entry(
                f"bundled-{tile['id']}",
                tile["name"],
                design,
                library=True,
                labels=data["rule_sets"],
            )
        )
    return found


def designs_for(doc: dict, stage) -> list[dict]:
    """The palette designs of a builder page: the ``stage``'s own tiles (the site library's when
    ``stage`` is None) and those the map's own file carries that they lack."""
    rows = stage_tiles.rows(stage) if stage is not None else library.library_rows()
    found = [entry(d) for d in rows]
    known = {d["id"] for d in found}
    found += [from_document(k, v) for k, v in doc["tile_set"]["designs"].items() if k not in known]
    return found


def notes_for(designs: list[dict], layout: dict | None) -> dict[str, list[str]]:
    """``{design id: [note, ...]}`` of the designs the rules cannot fully use: a link to an input
    ``layout`` lacks (``"<name>: not available with the current rule set"``) and a link the rules lost
    earlier (``"<name>: no link to <inputs> any more; relink it on the Tile set tab"``). ``layout``
    None (no rule set, or the public builder): no notes."""
    if layout is None:
        return {}
    out = {}
    for d in designs:
        notes = sets.link_attrs({"links": d["links"]}, layout).notes
        if d["lost_links"]:
            names = ", ".join(sets.input_name(k["input"], layout) for k in d["lost_links"])
            notes.append(f"{d['name']}: no link to {names} any more; relink it on the Tile set tab")
        if notes:
            out[d["id"]] = notes
    return out
