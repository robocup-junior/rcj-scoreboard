"""Tiny Line maps in the map document's own format, drawn as rows of design names.

``line_doc(["h* h dead_w"])``: one row of three tiles, ``*`` marks the start tile, ``.`` is no tile
(a cell of the evacuation zone has none). ``elements`` puts things on tiles: ``{(x, y): {"obstacle":
1, "checkpoint": True}}``. The evacuation zone's entrance and exit are tiles of a role (D89): ``in_n`` is
an entrance tile whose one connection (its door) is the north edge, ``out_e`` an exit tile whose line
goes on east; ``in_e``, ``out_s`` and so on for the other sides.
``walls``: ``[(x, y, "north" | "west")]``. The designs (rotation 0 everywhere) name the sides the
line joins. The map embeds the library's seed types of the Line league (and ``extra_types``).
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
    # two ways in, both leave east (a start tile that is also the exit tile of the zone)
    "ws_e": {"paths": {"west": "east", "south": "east"}},
    # the end tile takes the line in from any side (a test tile: a real one has one connection)
    "goal": {"paths": {"west": "east", "north": "south"}, "role": "end"},
    "stub": {"paths": {"west": "east", "east": "west"}},
    **{
        f"{short}_{side[0]}": {"paths": {side: side}, "role": role}
        for short, role in (("in", "zone_entrance"), ("out", "zone_exit"))
        for side in ("north", "east", "south", "west")
    },
}


# A zone of cells (1, 1) to (3, 1): the entrance tile on (1, 1), its door the north edge where the line
# comes in, the exit tile (4, 1) beside the zone, and walls round the rest of its border. Row 0 runs to
# the entrance, the line begins again on (4, 1) and goes on east.
ZONE_ROWS = ["h* ws . . . .", ". in_n . . out_e goal", ". . . . . ."]
ZONE_WALLS = [(1, 1, "west"), (2, 1, "north"), (3, 1, "north")] + [
    (x, 2, "north") for x in (1, 2, 3)
]


def line_doc(rows, elements=None, *, walls=(), extra_designs=None, extra_types=()):
    """The map document of ``rows`` (a list of strings of design names, see the module doc)."""
    designs = {**DESIGNS, **(extra_designs or {})}
    tiles, start = [], None
    for y, row in enumerate(rows):
        for x, token in enumerate(row.split()):
            if token == ".":
                continue
            name = token.rstrip("*")
            tiles.append({"x": x, "y": y, "z": 0, "design": name})
            if "*" in token[len(name) :]:
                start = {"x": x, "y": y, "z": 0}
    used = {t["design"] for t in tiles}
    placed = []
    for (x, y), things in (elements or {}).items():
        for type_id, count in things.items():
            wall = {"wall": count} if isinstance(count, str) else {}
            attrs = {"count": count} if not isinstance(count, (bool, str)) else {}
            where = wall.get("wall", 0)
            placed.append(
                {
                    "id": f"{type_id}@{x},{y},0#{where}",
                    "type": type_id,
                    "tile": [x, y, 0],
                    **wall,
                    "attrs": attrs,
                }
            )
    return map_format.read(
        {
            "format": map_format.FORMAT,
            "version": map_format.VERSION,
            "league": "line",
            "size": {"width": max(len(r.split()) for r in rows), "length": len(rows)},
            "start": start,
            "types": [*seed_types("line").values(), *extra_types],
            "tile_set": {"id": "", "designs": {n: designs[n] for n in used}},
            "tiles": tiles,
            "walls": [{"x": x, "y": y, "z": 0, "side": side} for x, y, side in walls],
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
        "dead_end": ("Dead end", "tile-5.png", [], {"left": "left"}),
        "dead_end_2": ("Dead end 2", "tile-6.png", [], {"bottom": "bottom"}),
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
