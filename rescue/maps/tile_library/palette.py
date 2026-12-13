"""The tile designs a Line map builder offers, as the page's data (D45, D67, D68).

A **palette design** is what the browser places and embeds in a map's file: ``{id, name, kind, role,
image, shapes, edges, links, svg, paths, goal, tagged, library}`` plus ``attrs`` and ``drawing``,
which only the route and the file of version 1 still read. ``id`` is the key the document's
``tile_set.designs`` keeps it under (``lib-<pk>`` for a library design); ``shapes``, ``edges`` and
``links`` are the design as :mod:`rescue.maps.tile_library.connections` reads it; ``paths`` use the
document's sides (north, east, south, west) and ``tagged`` says whether the stage's rule set is one of
the design's tags (always true without a rule set). A design a map file carries that the library does
not have (an imported map) is listed too, with ``library`` false, so its tiles can still be drawn.

The tile **set** is a library subset: ``all`` (every design is usable) or ``tagged`` (the designs
tagged for the stage's rule set). A map keeps its choice in ``tile_set.id``. Inside a tournament an
embedded design's links are checked against the rule set's layout with
:func:`rescue.maps.tile_library.sets.link_attrs`; the public builder has no rule set, so every link
stays and there are no notes.
"""

from __future__ import annotations

import copy
import functools
import json

from rescue.maps import line_route
from rescue.maps.tile_library import connections, drawing, library, sets
from rescue.models import RescueTileDesign

ALL, TAGGED = "all", "tagged"
SIDE = {"left": "west", "top": "north", "right": "east", "bottom": "south"}
TILE_PICTURES = "images/rescue/line/tiles/"


def key_of(design: RescueTileDesign) -> str:
    return f"lib-{design.pk}"


def document_paths(paths: dict) -> dict:
    """``{entry: exit}`` in the library's sides (left, top, ...) as the document's sides."""
    return {SIDE[a]: SIDE[b] for a, b in paths.items() if a in SIDE and b in SIDE}


def _attrs(links: list[dict]) -> dict:
    """The older ``attrs`` the route reads: element type id (the input's id without ``in_``) -> count."""
    return {link["input"].removeprefix("in_"): link["count"] for link in links}


def _entry(key: str, name: str, design: dict, *, image: str, tagged: bool, library: bool) -> dict:
    shapes = drawing.canonical_shapes(design.get("shapes", []))
    is_drawing = design["kind"] == RescueTileDesign.Kind.DRAWING
    return {
        "id": key,
        "name": name,
        "kind": design["kind"],
        "role": design.get("role", "normal"),
        "image": image,
        "shapes": shapes,
        "edges": connections.design_edges({**design, "shapes": shapes}),
        "links": sets.canonical_links(design.get("links", [])),
        "svg": drawing.to_svg(shapes) if is_drawing else "",
        "paths": document_paths(connections.design_paths({**design, "shapes": shapes})),
        "goal": (not is_drawing) and image in line_route.GOAL_IMAGES,
        "attrs": _attrs(design.get("links", [])),
        "drawing": {"size_mm": drawing.SIZE_MM, "strokes": shapes} if is_drawing else None,
        "tagged": tagged,
        "library": library,
    }


def entry(design: RescueTileDesign, *, tagged: bool = True) -> dict:
    """The palette design of a library row."""
    return _entry(
        key_of(design),
        design.name,
        {
            "kind": design.kind,
            "role": design.role,
            "shapes": design.shapes,
            "paths": design.paths,
            "links": design.links,
        },
        image=design.image,
        tagged=tagged,
        library=True,
    )


def from_document(key: str, design: dict) -> dict:
    """The palette design of one a map file carries."""
    shapes = design.get("shapes") or (design.get("drawing") or {}).get("strokes") or []
    kind = "drawing" if shapes else "picture"
    links = design.get("links") or [
        {"input": f"in_{t}", "count": n} for t, n in design.get("attrs", {}).items()
    ]
    found = _entry(
        key,
        design.get("name") or key,
        {
            "kind": kind,
            "role": design.get("role", "normal"),
            "shapes": shapes,
            "paths": {
                connections.LEGACY[a]: connections.LEGACY[b] for a, b in design["paths"].items()
            },
            "links": links,
        },
        image=design.get("image", ""),
        tagged=False,
        library=False,
    )
    return {**found, "goal": bool(design.get("goal"))}


def chosen(doc: dict, rule_set) -> str:
    """The tile set a map uses: its own choice, ``tagged`` by default inside a tournament, always
    ``all`` without a rule set."""
    if rule_set is None:
        return ALL
    return doc["tile_set"]["id"] if doc["tile_set"]["id"] in (ALL, TAGGED) else TAGGED


@functools.cache
def _bundled() -> tuple[dict, ...]:
    return tuple(_read_bundled())


def bundled_designs() -> list[dict]:
    """A copy of the bundled palette entries (read and derived once per process)."""
    return [copy.deepcopy(entry) for entry in _bundled()]


def _read_bundled() -> list[dict]:
    """The committee's bundled designs as palette entries, read from the bundled file without the
    database: what the public builder offers when the site library was never loaded, so its Line
    palette is never empty. Their ids are ``bundled-<name>``."""
    data = json.loads(library.BUNDLED.read_text(encoding="utf-8"))
    found = []
    for tile in data["tiles"]:
        drawn = "shapes" in tile
        design = {
            "kind": "drawing" if drawn else "picture",
            "role": tile.get("role", "normal"),
            "shapes": tile.get("shapes", []),
            "paths": {} if drawn else tile["paths"],
            "links": tile["links"],
        }
        found.append(
            _entry(
                f"bundled-{tile['name']}",
                tile["name"],
                design,
                image="" if drawn else tile["image"],
                tagged=True,
                library=True,
            )
        )
    return found


def designs_for(doc: dict, rule_set) -> list[dict]:
    """The palette designs of a builder page: the library's (each marked ``tagged`` for ``rule_set``)
    and those the map's own file carries that the library lacks."""
    rows = list(RescueTileDesign.objects.prefetch_related("rule_sets"))
    tagged = {d.pk for d in sets.usable_designs(rows, rule_set)}
    found = [entry(d, tagged=d.pk in tagged) for d in rows]
    known = {d["id"] for d in found}
    found += [from_document(k, v) for k, v in doc["tile_set"]["designs"].items() if k not in known]
    return found


def notes_for(designs: list[dict], layout: dict | None) -> dict[str, list[str]]:
    """``{design id: [note, ...]}`` of the designs with a link to an input ``layout`` lacks:
    ``"<name>: not available with the current rule set"``. ``layout`` None (no rule set, or the
    public builder): no notes."""
    if layout is None:
        return {}
    out = {}
    for d in designs:
        linked = sets.link_attrs({"links": d["links"]}, layout)
        if linked.cleared:
            out[d["id"]] = linked.notes
    return out
