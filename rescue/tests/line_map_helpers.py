"""Tiny Line maps in the map document's own format, drawn as rows of design names.

``line_doc(["h* h dead_w"])``: one row of three tiles, ``*`` marks the start tile, ``.`` is no tile
(a cell of the evacuation zone has none). ``elements`` puts things on tiles: ``{(x, y): {"obstacle":
1, "checkpoint": True}}``; a type placed on a tile edge takes the side: ``{"zone_entrance": "north"}``
(the evacuation zone's entrance and exit, D101: each on the tile before the zone, its edge facing it).
``walls``: ``[(x, y, "north" | "west")]``. The designs (rotation 0 everywhere) name the sides the
line joins. The map embeds the library's seed types of the Line league (and ``extra_types``).
"""

from rescue.elements.seeds import seed_types
from rescue.maps import format as map_format

CENTRE = (150, 150)
_MID = {"north": (150, 0), "east": (300, 150), "south": (150, 300), "west": (0, 150)}
_AWAY = {"north": (0, -1), "east": (1, 0), "south": (0, 1), "west": (-1, 0)}
# the angle of a marker on the branch a robot comes in by
_HEADING = {"west": 0, "north": 90, "east": 180, "south": 270}
_SIDES = ("north", "east", "south", "west")
_READING = ("west", "north", "east", "south")
_OPPOSITE = {"north": "south", "south": "north", "east": "west", "west": "east"}


def drawn(paths, also=()):
    """The shapes of a tile whose line joins the sides in ``paths`` (``{entry side: exit side}``, the
    document's words): from each side's middle to the centre; where three or four sides meet, green
    markers on the entry branch send the robot on (a turn: one marker, round: one on each hand). A
    dead end is a T: ``also`` names its other two sides, else they are the two at right angles."""
    sides = sorted({s for pair in paths.items() for s in pair} | set(also), key=_READING.index)
    black = {"kind": "line", "colour": "#000000", "width": 15}
    if len(sides) == 1:  # a dead end: a T whose stem is that side
        sides = sorted(
            {sides[0], *_SIDES[(_SIDES.index(sides[0]) + 1) % 2 :: 2]}, key=_READING.index
        )
    if len(sides) == 2:
        a, b = sides
        corner = _OPPOSITE[a] != b
        return (
            [{**black, "kind": "polyline", "points": [_MID[a], CENTRE, _MID[b]]}]
            if corner
            else [{**black, "points": [_MID[a], _MID[b]]}]
        )
    shapes = [{**black, "points": [_MID[s], CENTRE]} for s in sides]
    for entry, out in paths.items():
        facing = (-_AWAY[entry][0], -_AWAY[entry][1])  # the way the robot drives in
        left, right = (facing[1], -facing[0]), (-facing[1], facing[0])  # screen y runs down
        ax, ay = _AWAY[entry]
        wanted = [left, right] if out == entry else [v for v in (left, right) if v == _AWAY[out]]
        for vx, vy in wanted:  # a marker on the branch, 25 mm to the side the robot turns to
            at = [150 + ax * 60 + vx * 25, 150 + ay * 60 + vy * 25]
            shapes.append(
                {"kind": "marker", "colour": "#00a551", "points": [at], "angle": _HEADING[entry]}
            )
    return shapes


def design(paths, also=(), **more):
    """A tile design that joins the sides of ``paths`` (``{entry side: exit side}``), drawn by :func:`drawn`."""
    return {"shapes": drawn(paths, also), **more}


DESIGNS = {
    "h": design({"west": "east", "east": "west"}),
    "v": design({"north": "south", "south": "north"}),
    "ws": design({"west": "south", "south": "west"}),
    "wn": design({"west": "north", "north": "west"}),
    "es": design({"east": "south", "south": "east"}),
    "en": design({"east": "north", "north": "east"}),
    # a dead end: the line turns the robot round
    "dead_w": design({"west": "west"}),
    "dead_s": design({"south": "south"}),
    "cross": design(
        {"west": "east", "east": "west", "north": "south", "south": "north"},
        links=[{"input": "in_intersection", "count": 1}],
    ),
    # two ways in, both leave east (a start tile that is also the exit tile of the zone)
    "ws_e": design({"west": "east", "south": "east"}),
    # the end tile takes the line in from any side (a test tile: a real one has one connection)
    "goal": design({"west": "east", "north": "south"}, role="end"),
    "stub": design({"west": "east", "east": "west"}),
    # a start tile: its line begins inside it and leaves east
    "begin": {
        "shapes": [
            {"kind": "line", "colour": "#000000", "width": 15, "points": [CENTRE, _MID["east"]]}
        ],
        "role": "start",
    },
}


# A zone of cells (1, 1) to (3, 1), no tiles on them: the entrance on the south edge of the tile (1, 0)
# above it, where the line comes in, the exit on the west edge of the tile (4, 1) beside the zone, and
# walls round the rest of its border. Row 0 runs to the entrance, the line begins again on (4, 1).
ZONE_ROWS = ["h* ws . . . .", ". . . . h goal", ". . . . . ."]
ZONE_MARKS = {(1, 0): {"zone_entrance": "south"}, (4, 1): {"zone_exit": "west"}}
ZONE_WALLS = [(1, 1, "west"), (2, 1, "north"), (3, 1, "north")] + [
    (x, 2, "north") for x in (1, 2, 3)
]


def line_doc(
    rows, elements=None, *, walls=(), extra_designs=None, extra_types=(), league_type="standard"
):
    """The map document of ``rows`` (a list of strings of design names, see the module doc);
    ``league_type``: ``standard`` or ``entry`` (D104)."""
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
            "league_type": league_type,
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
    """A few tile designs by short name: with ``stage`` the stage's own tiles, labelled with the label
    its builder opens on; else the site library's (no label)."""
    from rescue.maps.tile_library import stage_tiles
    from rescue.models import RescueTileDesign

    rows = {
        "straight": ("Straight", [], {"west": "east", "east": "west"}),
        "corner": ("Corner", [], {"west": "south", "south": "west"}),
        "gap": ("Gap tile", [{"input": "in_gap", "count": 1}], {"west": "east", "east": "west"}),
        "dead_end": ("Dead end", [], {"west": "west"}),
        "dead_end_2": ("Dead end 2", [], {"south": "south"}),
    }
    label = stage_tiles.stage_label(stage) if stage is not None else ""
    return {
        key: RescueTileDesign.objects.create(
            stage=stage,
            name=name,
            kind=RescueTileDesign.Kind.DRAWING,
            shapes=drawn(paths),
            links=links,
            labels=[label] if label else [],
        )
        for key, (name, links, paths) in rows.items()
    }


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
