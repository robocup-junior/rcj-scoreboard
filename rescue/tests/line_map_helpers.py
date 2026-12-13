"""Tiny Line maps in the map document's own format, drawn as rows of design names.

``line_doc(["h* h dead_w"])``: one row of three tiles, ``*`` marks the start tile and ``+`` the
restart tile, ``.`` is no tile. ``elements`` puts things on tiles: ``{(x, y): {"obstacle": 1,
"checkpoint": True}}``. The designs (rotation 0 everywhere) name the sides the line joins. The map
embeds the library's seed types of the Line league (and ``extra_types``).
"""

from rescue.elements.seeds import seed_types
from rescue.maps import format as map_format

DESIGNS = {
    "h": {"paths": {"west": "east", "east": "west"}},
    "v": {"paths": {"north": "south", "south": "north"}},
    "ws": {"paths": {"west": "south", "south": "west"}},
    "wn": {"paths": {"west": "north", "north": "west"}},
    "es": {"paths": {"east": "south", "south": "east"}},
    "en": {"paths": {"east": "north", "north": "east"}},
    # a dead end: the line turns the robot round
    "dead_w": {"paths": {"west": "west"}},
    "dead_s": {"paths": {"south": "south"}},
    "cross": {
        "paths": {"west": "east", "east": "west", "north": "south", "south": "north"},
        "links": [{"input": "in_intersection", "count": 1}],
    },
    # two ways in, both leave east (a start tile that is also the restart tile)
    "ws_e": {"paths": {"west": "east", "south": "east"}},
    "zone": {"paths": {}, "zone": True},
    "goal": {"paths": {"west": "east"}, "goal": True},
    "stub": {"paths": {"west": "east", "east": "west"}},
}


def line_doc(rows, elements=None, *, extra_designs=None, extra_types=()):
    """The map document of ``rows`` (a list of strings of design names, see the module doc)."""
    designs = {**DESIGNS, **(extra_designs or {})}
    tiles, start, start2 = [], None, None
    for y, row in enumerate(rows):
        for x, token in enumerate(row.split()):
            if token == ".":
                continue
            name = token.rstrip("*+")
            tiles.append({"x": x, "y": y, "z": 0, "design": name})
            if "*" in token[len(name) :]:
                start = {"x": x, "y": y, "z": 0}
            if "+" in token[len(name) :]:
                start2 = {"x": x, "y": y, "z": 0}
    used = {t["design"] for t in tiles}
    placed = []
    for (x, y), things in (elements or {}).items():
        for type_id, count in things.items():
            attrs = {"count": count} if count is not True else {}
            placed.append(
                {"id": f"{type_id}@{x},{y},0#0", "type": type_id, "tile": [x, y, 0], "attrs": attrs}
            )
    return map_format.read(
        {
            "format": map_format.FORMAT,
            "version": map_format.VERSION,
            "league": "line",
            "size": {"width": max(len(r.split()) for r in rows), "length": len(rows)},
            "start": start,
            "start2": start2,
            "types": [*seed_types("line").values(), *extra_types],
            "tile_set": {"id": "", "designs": {n: designs[n] for n in used}},
            "tiles": tiles,
            "elements": placed,
            "victims": {"live": 1, "dead": 1},
        }
    )


def route_of(doc):
    """``[(x, y, enter, exit)]`` of the passages of ``doc``'s route."""
    return [(*p["tile"][:2], p["enter"], p["exit"]) for p in doc["route"]["passages"]]


def library_designs(stage=None):
    """A few tile designs in the site library, by short name; with ``stage`` they are tagged for the
    stage's rule set (so a tournament map's "tagged" tile set offers them), else for none."""
    from rescue.models import RescueTileDesign
    from rescue.rules.service import rule_set_for

    rows = {
        "straight": ("Straight", "tile-0.png", [], {"left": "right", "right": "left"}),
        "corner": ("Corner", "tile-3.png", [], {"left": "bottom", "bottom": "left"}),
        "gap": (
            "Gap tile",
            "tile-11.png",
            [{"input": "in_gap", "count": 1}],
            {"left": "right", "right": "left"},
        ),
        "zone": ("Zone", "ev1.png", [], {}),
        "exit": ("Exit", "exit.png", [], {"bottom": "top"}),
    }
    rule_set = rule_set_for(stage) if stage is not None else None
    made = {}
    for key, (name, image, links, paths) in rows.items():
        design = RescueTileDesign.objects.create(
            name=name, kind=RescueTileDesign.Kind.PICTURE, image=image, links=links, paths=paths
        )
        if rule_set is not None:
            design.rule_sets.add(rule_set)
        made[key] = design
    return made


def without_input(stage, input_id):
    """The stage's rule set with the input ``input_id`` (and its links) taken away."""
    from rescue.rules.service import rule_set_for

    rule_set = rule_set_for(stage)
    graph = rule_set.definition
    graph["nodes"] = [n for n in graph["nodes"] if n["id"] != input_id]
    graph["links"] = [
        link
        for link in graph["links"]
        if input_id not in (link["from"]["node"], link["to"]["node"])
    ]
    rule_set.save()
