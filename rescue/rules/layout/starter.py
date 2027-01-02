"""A valid layout for any rule graph: the bundled graphs from their ``binds``, any other from the
types of its inputs. The judge screen and the map builder read the result, never ``binds``.

A layout says how each input is entered (``inputs``) and what the controls do; it names no element
type (spec D60, D69): a type of a map names the input it feeds. A map-entered input has
``{"enter": "map"}`` (``weights``: a placement that counts n gives n tick rows)."""

from __future__ import annotations

from rescue.rules.layout import model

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


def _field_keys(node: dict) -> list[str]:
    fields = (node.get("settings") or {}).get("fields") or []
    return [f.get("key") for f in fields if isinstance(f, dict)]


def _list_entry(node: dict, rows: str) -> dict:
    keys = _field_keys(node)
    by_map = {
        "stretches": {"tiles"},
        "last_stretch": {"tiles"},
        "element": {"type", "state", "tile"},
    }
    fields = {k: ("map" if k in by_map.get(rows, ()) else "judge") for k in keys}
    if rows == "element":
        fields.update(
            {k: v for k, v in (("tile", "map-computed"), ("scored", "judge-on-map")) if k in fields}
        )
    if rows == "added":
        fields = {k: "judge" for k in keys}
    return {"rows": rows, "fields": fields}


#: The victims a judge may add to the evacuation order, by kind, at most what the map holds.
VICTIM_LIMIT = {"kind": {"live": "map.live_victims", "dead": "map.dead_victims"}}


def _unbound_rows(node: dict, graph: dict) -> str:
    """The rows of a list with no bind: Line's second tiles + lack of progress list is the stretch
    after the last checkpoint (the bundled Line 2026 leaves its bind empty); any other is entered
    by the judge."""
    if graph.get("league") == "line" and set(_field_keys(node)) == {"tiles", "lop"}:
        return "last_stretch"
    return "added"


#: The lack of progress of a stretch whose checkpoint was not reached, until an organizer changes the rule.
NOT_REACHED_LOP = 3


def _round_controls(graph: dict, inputs: dict) -> dict:
    """The Line judge's round control (spec D18, D36): *Checkpoint reached* (Yes goes on to the
    next stretch, which the screen's flow does; No fills the graph's own *reached* field, or its
    lack of progress is raised by a score rule, see :func:`_round_rules`). Only for a graph with
    Line stretches."""
    rounds = _round_inputs(inputs)
    if not rounds:
        return {}
    nodes = {n["id"]: n for n in graph["nodes"]}
    fills = next(
        ({"input": i, "field": "reached"} for i in rounds if "reached" in _field_keys(nodes[i])),
        None,
    )
    return {
        model.CHECKPOINT: {
            "label": "Checkpoint reached",
            "kind": "yesno",
            "per": "round",
            "checkpoint": True,  # the stretch's own question: the judge screen's round dots follow it
            "fills": fills,
        },
        model.FINISHED: {
            "label": "Reached the end",
            "kind": "yesno",
            "per": "round",
            "fills": None,
        },
    }


def _round_inputs(inputs: dict) -> list[str]:
    return [i for i, e in inputs.items() if e.get("rows") in ("stretches", "last_stretch")]


def _round_rules(graph: dict, inputs: dict) -> list[dict]:
    """*Checkpoint reached* = No raises the lack of progress of its own stretch to at least 3 (an
    organizer may change it to "set N" or "add N") unless the graph has its own *reached* field,
    which the control fills."""
    rounds = _round_inputs(inputs)
    nodes = {n["id"]: n for n in graph["nodes"]}
    if any("reached" in _field_keys(nodes[i]) for i in rounds):
        return []
    return [
        {
            "id": f"reached-no-{i}",
            "if": {"is": {"answer": "reached"}, "value": "no"},
            "op": "at_least",
            "input": i,
            "field": "lop",
            "value": NOT_REACHED_LOP,
            "scope": "stretch",
        }
        for i in rounds
        if "lop" in _field_keys(nodes[i])
    ]


def starter(graph: dict) -> dict:
    """The layout of ``graph`` as a deep, valid document. Never reads anything stored."""
    inputs = starter_inputs(graph)
    return model.canonical(
        {
            "format": model.FORMAT,
            "version": model.VERSION,
            "graph_hash": model.graph_hash(graph),
            "controls": _round_controls(graph, inputs),
            "score_rules": _round_rules(graph, inputs),
            "inputs": inputs,
        }
    )


def starter_inputs(graph: dict) -> dict:
    """How each input of ``graph`` is entered when nothing says otherwise."""
    inputs: dict[str, dict] = {}
    for node in graph["nodes"]:
        kind, bind = node.get("type"), node.get("binds") or ""
        if kind not in INPUT_TYPES:
            continue
        match kind:
            case "ticks":
                inputs[node["id"]] = {
                    "enter": "map",
                    **({"weights": True} if bind in WEIGHTED_BINDS else {}),
                }
            case "tick":
                inputs[node["id"]] = (
                    {"enter": "flow"} if bind == "line.showed_up" else {"enter": "panel"}
                )
            case "time":
                inputs[node["id"]] = {"enter": "clock"}
            case "list":
                rows = ROWS_BINDS.get(bind) or _unbound_rows(node, graph)
                entry = _list_entry(node, rows)
                if bind == "line.victims":
                    entry["limit"] = VICTIM_LIMIT
                inputs[node["id"]] = entry
            case _:  # count, capped
                if bind in DERIVED_BINDS:
                    inputs[node["id"]] = {"enter": "derived", "derived": DERIVED_BINDS[bind]}
                else:
                    inputs[node["id"]] = {"enter": "panel"}
    return inputs
