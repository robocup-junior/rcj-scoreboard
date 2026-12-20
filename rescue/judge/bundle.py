"""What the judge pages and the designer's preview get as JSON: the stage's judge screen (blocks,
groups, chips and arrangements) with its links filled, the tile tables, the rules' side of every input (how it is entered, its fields and limits), the controls, the run
limit and, for a Line or Maze stage with a map, what the map holds as chips.

``build(stage, run)`` is the one function: ``run`` None draws the designer's preview (on the map the
designer picked, else the stage's first, if it has one); a judge page gets :func:`for_run`, which adds ``run`` and
``page``. Shape::

    {"league": "line" | "maze", "entry": bool, "limit": seconds | None,
     "clock": {"input": the Time input the clock fills | None, "label": its name | ""},
     "screen": <rescue.judge.screen layout, linked: a block linked to an element type also names its input>,
     "tiles": {"grid": {"snap", "width", "height", "review_height": {device: px}, "safe_height": {device: px}}, "fixed": {id: {page, name, why, min, max, def}},
               "kinds": {kind: {min, max, def}},                        # rescue.judge.tiles
               "css": {"--rj-row": "56px", ...}},                      # rescue.judge.review_fit.css_vars: the sizes the renderer sets on .rj
     "inputs": {input id: {"label", "type", "enter", "rows", "fields": {key: {"label", "kind", "side",
                "min", "max", "options": [{"key", "label"}]}}, "min", "max", "limit": {field: {option: n}}}},
     "controls": {control id: {"label", "kind", "per", "closes_later", "fills", "when"}},
     "score_rules": [the rule set's score rules: rescue.rules.layout],
     "flow": [input ids Advance sets to yes],
     "map": None | {"id", "name", "width", "length", "floors",
                    "rounds": [{"id", "input", "tiles": [tile keys], "count", "zone": bool, "last": bool}],
                    "facts": {"victims": n},                                  # what the flows read
                    "tiles": {"x,y,z": {"kind": "normal|blue|black", "linear": bool}},   # Maze
                    "chips": {chip id: [{"id", "input", "tile", "wall", "type", "name", "round",
                                         "values", "state", "weight"}]}}}

A row's ``id`` is the key the judge's entry uses (``inputs[input][id]``); ``tile`` is ``"x,y,z"``;
``wall`` the edge a Maze victim sits on; ``round`` the Line stretch (``cp:<n>`` or ``last``) the tile
belongs to (None off the route).
"""

from __future__ import annotations

from core.rule_graph.catalogue import list_fields
from rescue.elements.schema import effect
from rescue.judge import review_fit, screen, tiles
from rescue.judge.rows import Placed, line_stretches, maze_victims
from rescue.maps import line_zone, maze_linear
from rescue.maps import model as map_model
from rescue.rules.service import clock_node, limit_of, rule_set_for, wanted_variant


def _fields(node: dict, entry: dict) -> dict:
    sides = entry.get("fields") or {}
    out = {}
    for f in list_fields(node):
        out[f["key"]] = {
            "label": f.get("label") or f["key"],
            "kind": f["kind"],
            "side": sides.get(f["key"], "judge"),
            "min": f.get("min"),
            "max": f.get("max"),
            "options": [
                {"key": o["key"], "label": o.get("label") or o["key"]}
                for o in f.get("options") or []
            ],
        }
    return out


def inputs_part(targets: screen.Targets, doc: dict | None) -> dict:
    """The rules' side of every input a judge may enter (not the clock, a derived count, the flow's
    tick), with the numbers of a ``limit`` worked out from the map."""
    from rescue.judge.values import map_count

    out = {}
    for ident, node in targets.nodes.items():
        entry = targets.inputs.get(ident)
        if not entry or entry.get("enter") in screen.NOT_TAPPED:
            continue
        settings = node.get("settings") or {}
        limit = (
            {
                key: {opt: map_count(doc, counted) for opt, counted in options.items()}
                for key, options in (entry.get("limit") or {}).items()
            }
            if doc
            else {}
        )
        out[ident] = {
            "label": node.get("label") or ident,
            "type": node["type"],
            "enter": entry.get("enter"),
            "rows": entry.get("rows"),
            "fields": _fields(node, entry) if node["type"] == "list" else {},
            "min": settings.get("min"),
            "max": settings.get("max"),
            "limit": limit,
        }
    return out


def _rounds(doc: dict, entry: bool) -> list[dict]:
    """The stretches of a Line map with the tiles of each, in route order."""
    path = map_model.line_path(doc, entry=entry)
    rounds, start = [], 0
    for position, step in enumerate(path):
        if any(item["item"] == map_model.CHECKPOINT for item in step["items"]):
            rounds.append((f"cp:{len(rounds) + 1}", [s["key"] for s in path[start : position + 1]]))
            start = position
    rounds.append(("last", [s["key"] for s in path[start:]]))
    return rounds


def _zone_round(doc: dict, rounds: list) -> str | None:
    """The stretch that holds the evacuation zone: the last one that passes the tile before the zone
    (where the line ends); the last stretch when the map has a zone and the route never names it."""
    if not line_zone.has_zone(doc):
        return None
    entrance = map_model.tile_key(line_zone.marks(doc, line_zone.ENTRANCE)[0]["tile"])
    found = [rid for rid, tiles in rounds if entrance in tiles]
    return found[-1] if found else "last"


def _maze_tiles(doc: dict) -> dict:
    """What the flows read of each Maze tile: its ``kind`` (black when a type that blocks the tile is
    on it, blue for a blue tile, else normal) and whether its walls make it ``linear``."""
    types = map_model.types(doc)
    linear = maze_linear.analyse(doc).linear
    held: dict[str, list[dict]] = {}
    for e in doc["elements"]:
        held.setdefault(map_model.tile_key(e["tile"]), []).append(types[e["type"]])
    out = {}
    for spot in map_model.maze_tiles(doc):
        tile = map_model.tile_key(spot)
        on = held.get(tile, [])
        kind = (
            "black"
            if any(effect(t, "no_entry") for t in on)
            else "blue"
            if any(t["id"] == "blue" for t in on)
            else "normal"
        )
        out[tile] = {"kind": kind, "linear": tile in linear}
    return out


def _victims(doc: dict, league: str) -> int:
    if league == "maze":
        return len(maze_victims(doc))
    return sum(map_model.victim_counts(doc).values())


def _map_part(
    targets: screen.Targets, layout: dict, doc: dict, league: str, entry: bool, map_id: int
) -> dict:
    placed = Placed(league, doc, {i: e for i, e in targets.inputs.items()}, entry=entry)
    rounds, round_of = [], {}
    if league == "line":
        stretches = {r["id"]: r for r in line_stretches(doc, entry=entry)}
        by_input = {}
        for ident in targets.rounds():
            by_input[targets.inputs[ident]["rows"]] = ident
        zone = _zone_round(doc, _rounds(doc, entry))
        for rid, tiles in _rounds(doc, entry):
            source = "last_stretch" if rid == "last" else "stretches"
            rounds.append(
                {
                    "id": rid,
                    "input": by_input.get(source),
                    "tiles": tiles,
                    "count": stretches[rid]["tiles"],
                    "zone": rid == zone,
                    "last": rid == "last",
                }
            )
            for tile in tiles:
                round_of.setdefault(tile, rid)
    elements = {e["id"]: e for e in doc["elements"]}
    chips = {c["id"]: c for c in layout["chips"] if c["link"]}
    feeds = {}  # input -> chip that claims the rows no element type names (tile graphics)
    for chip in chips.values():
        link = chip["link"]
        fed = (
            link["input"]
            if "input" in link
            else (targets.types[link["element_type"]].get("link") or {}).get("input")
        )
        if fed and (fed not in feeds or "input" in link):
            feeds[fed] = chip["id"]
    shown: dict[str, list[dict]] = {}
    for chip in chips.values():
        link = chip["link"]
        if "input" in link:
            ident, kind = link["input"], None
        else:
            kind = link["element_type"]
            ident = (targets.types[kind].get("link") or {}).get("input")
        rows = []
        for r in placed.of_input(ident) if ident else []:
            if r["type"] == kind or (r["type"] is None and feeds.get(ident) == chip["id"]):
                element = elements.get(r["id"]) or {}
                rows.append(
                    {
                        "id": r["id"],
                        "input": ident,
                        "tile": r["tile"],
                        "wall": element.get("wall") or element.get("corner"),
                        "type": r["type"],
                        "name": (targets.types.get(r["type"] or "") or {}).get("name")
                        or chip["label"],
                        "round": round_of.get(r["tile"]),
                        "values": r["values"],
                        "state": r["values"].get("state") or r["facts"].get("state"),
                        "weight": r["weight"],
                    }
                )
        shown[chip["id"]] = rows
    width, length, floors = map_model.size(doc)
    return {
        "id": map_id,
        "name": doc.get("name", ""),
        "width": width,
        "length": length,
        "floors": floors,
        "rounds": rounds,
        "facts": {"victims": _victims(doc, league)},
        "tiles": _maze_tiles(doc) if league == "maze" else {},
        "chips": shown,
    }


def _design_map(stage, map_pk=None):
    """The stage's map the designer draws its preview on: the one asked for (``map_pk``), else the stage's first."""
    maps = stage.rescue_maps.order_by("pk")
    return (maps.filter(pk=map_pk).first() if map_pk else None) or maps.first()


def review_facts(stage, targets: screen.Targets, layout: dict) -> list[dict]:
    """What the Review list holds for each map of ``stage`` (:mod:`rescue.judge.review_fit`): its name,
    its stretches (Line) and the rows of "On the map"."""
    entry = wanted_variant(stage) == "entry"
    out = []
    for row in stage.rescue_maps.order_by("pk"):
        part = _map_part(targets, layout, map_model.load(row), stage.stage_type, entry, row.pk)
        out.append(
            {
                "name": row.name or f"Map {row.pk}",
                "stretches": len(part["rounds"]) or None,
                "map_rows": sum(len(rows) for rows in part["chips"].values()),
            }
        )
    return out


def build(stage, run=None, *, draft=None, map_pk=None) -> dict:
    """The JSON of ``stage``'s judge screen for ``run`` (None: the designer's preview). ``draft``
    (the designer's unsaved work: ``{"layout": a read screen, "controls": the rule set's controls,
    "score_rules": the score rules the flows compile to}``) is drawn in place of what is stored; the preview is drawn on the stage's map ``map_pk`` (default: its first).
    Raises :class:`rescue.rules.service.NoRuleSet` for a stage without usable rules."""
    rule_set = rule_set_for(stage)
    row = screen.for_stage(stage)
    targets = screen.targets_for(stage)
    if draft is None:
        layout = screen.resolved(row, targets)
        score_rules = rule_set.effective_layout().get("score_rules", [])
    else:
        targets.controls = draft["controls"]
        layout = screen.with_inputs(screen.link(draft["layout"], targets), targets)
        score_rules = draft.get("score_rules")
        if score_rules is None:  # the flows do not compile yet: the stored ones stand
            score_rules = rule_set.effective_layout().get("score_rules", [])
    league, entry = stage.stage_type, wanted_variant(stage) == "entry"
    map_row = run.map if run is not None else _design_map(stage, map_pk)
    return _assemble(rule_set, targets, layout, league, entry, map_row, score_rules)


def build_for_rules(rule_set, league: str, entry: bool, layout: dict) -> dict:
    """The JSON of a library template's ``layout`` (a read screen, links empty) on ``rule_set``'s
    inputs: no stage, no map and no element types, so nothing can be linked and the map tile
    draws an empty frame (the site library's editor)."""
    targets = screen.Targets.of(rule_set.definition, rule_set.effective_layout(), league=league)
    return _assemble(
        rule_set,
        targets,
        layout,
        league,
        entry,
        None,
        rule_set.effective_layout().get("score_rules", []),
    )


def _assemble(rule_set, targets, layout, league, entry, map_row, score_rules) -> dict:
    node = clock_node(rule_set.definition, (layout.get("clock") or {}).get("link", {}).get("input"))
    limit = limit_of(node)
    doc = map_model.load(map_row) if map_row is not None else None
    return {
        "league": league,
        "entry": entry,
        "limit": limit,
        "clock": {"input": (node or {}).get("id"), "label": (node or {}).get("label") or ""},
        "screen": layout,
        "tiles": {
            **(part := tiles.bundle_part()),
            "grid": {
                **part["grid"],
                "safe_height": {d: review_fit.safe_height(d) for d in tiles.DEVICES},
            },
            "css": review_fit.css_vars(),
        },
        "inputs": inputs_part(targets, doc),
        "controls": targets.controls,
        "score_rules": score_rules,
        "flow": [i for i, e in targets.inputs.items() if e.get("enter") == "flow"],
        "map": _map_part(targets, layout, doc, league, entry, map_row.pk) if doc else None,
    }


def flow_inputs(stage) -> list[str]:
    """The inputs Advance sets to yes (the layout's ``flow`` entries, e.g. Line Entry's Showed up)."""
    return [i for i, e in screen.targets_for(stage).inputs.items() if e.get("enter") == "flow"]


def for_run(stage, run, page: str, caps, csrf: str) -> dict:
    """:func:`build` for a judge page: the screen drawn for ``run`` plus ``run`` (the run, its team,
    the stored draft, the signatures and the endpoints: :mod:`rescue.judge.run_part`) and ``page``
    (``start``, ``scoring`` or ``review``)."""
    from rescue.judge import run_part

    return {**build(stage, run), "run": run_part.build(stage, run, caps, csrf), "page": page}
