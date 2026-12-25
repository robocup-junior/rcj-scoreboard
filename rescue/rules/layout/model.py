"""How a judge enters each input of a rule graph, worked out from the graph itself: from what a node
``binds``, else from its type. The judge code and the map builder read the result, never ``binds``.

An entry names no element type: a type of a map names the input it feeds (``link``)."""

from __future__ import annotations

INPUT_TYPES = ("tick", "ticks", "count", "capped", "time", "list")

#: Count inputs the map or the other entries already decide (Line Entry): nobody enters them.
DERIVED_BINDS = {
    "line.lops_total": "lops_total",
    "line.lops_evac": "lops_evac",
    "line.live_victims": "live_victims",
}
ROWS_BINDS = {
    "line.stretches": "stretches",
    "line.last_stretch": "last_stretch",
    "line.victims": "added",
    "maze.blue": "element",
    "maze.victims": "element",
}
#: Inputs whose placements count each copy on a tile as a row of their own (an obstacle with a
#: count of two is two obstacles; a tile with two gaps is one gap tile).
WEIGHTED_BINDS = {"line.items.intersection", "line.items.obstacle", "line.items.seesaw"}
#: The list fields the map fills, by row source, and how; the judge enters every other field.
MAP_FIELDS = {
    "stretches": {"tiles": "map"},
    "last_stretch": {"tiles": "map"},
    "element": {"type": "map", "state": "map", "tile": "map-computed", "scored": "judge-on-map"},
}


def _list_entry(node: dict, league: str) -> dict:
    fields = (node.get("settings") or {}).get("fields") or []
    keys = [f.get("key") for f in fields if isinstance(f, dict)]
    bind = node.get("binds") or ""
    rows = ROWS_BINDS.get(bind)
    if rows is None:
        # With no bind, Line's second tiles + lack of progress list is the stretch after the last
        # checkpoint (the bundled Line 2026 leaves its bind empty); any other is the judge's own.
        last = league == "line" and set(keys) == {"tiles", "lop"}
        rows = "last_stretch" if last else "added"
    sides = MAP_FIELDS.get(rows, {})
    entry = {"rows": rows, "fields": {k: sides.get(k, "judge") for k in keys}}
    if bind == "line.victims":  # at most the victims the map holds, by kind
        entry["limit"] = {"kind": ("live", "dead")}
    return entry


def inputs_of(graph: dict) -> dict[str, dict]:
    """``{input node id: entry}`` of ``graph``, in its order. ``{"enter": "map"}`` (``weights``: a
    placement that counts n gives n rows), ``"panel"``, ``"flow"``, ``"clock"`` or ``"derived"`` (with
    what it is ``derived`` from); a list has ``{"rows": source, "fields": {key: who fills it}}``
    (``limit``: the options of a field the judge may enter as often as the map holds them)."""
    inputs: dict[str, dict] = {}
    for node in graph["nodes"]:
        kind, bind = node.get("type"), node.get("binds") or ""
        match kind:
            case "ticks":
                entry = {"enter": "map", **({"weights": True} if bind in WEIGHTED_BINDS else {})}
            case "tick":
                entry = {"enter": "flow" if bind == "line.showed_up" else "panel"}
            case "time":
                entry = {"enter": "clock"}
            case "list":
                entry = _list_entry(node, graph.get("league", ""))
            case "count" | "capped" if bind in DERIVED_BINDS:
                entry = {"enter": "derived", "derived": DERIVED_BINDS[bind]}
            case "count" | "capped":
                entry = {"enter": "panel"}
            case _:
                continue
        inputs[node["id"]] = entry
    return inputs


def effective(graph: dict, stored) -> dict:
    """What migration ``rescue.0004`` reads a rule set's inputs from; no code stores a layout."""
    return stored or {"inputs": inputs_of(graph)}
