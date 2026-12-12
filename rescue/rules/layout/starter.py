"""A valid layout for any rule graph: the bundled graphs from their ``binds``, any other from the
types of its inputs. The judge screen and the map builder read the result, never ``binds``."""

from __future__ import annotations

from rescue.rules.layout import element_types as et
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
ELEMENT_TYPES_OF = {"maze.blue": ["blue"], "maze.victims": ["phi", "psi", "omega", "cognitive"]}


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


def starter(graph: dict) -> dict:
    """The layout of ``graph`` as a deep, valid document. Never reads anything stored."""
    league = graph.get("league")
    builtin = et.BUILTIN.get(league, dict)()
    types: dict[str, dict] = {}
    inputs: dict[str, dict] = {}
    for node in graph["nodes"]:
        kind, bind = node.get("type"), node.get("binds") or ""
        if kind not in INPUT_TYPES:
            continue
        match kind:
            case "ticks":
                type_id = et.TICKS_BINDS.get(bind)
                if type_id in builtin:
                    types[type_id] = {
                        **builtin[type_id],
                        "scored_by": {"input": node["id"]},
                        "enter": "map",
                    }
                else:
                    new = et.marker(node)
                    types[new["id"]] = new
                    type_id = new["id"]
                inputs[node["id"]] = {"enter": "map", "types": [type_id]}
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
                if rows == "element":
                    entry["types"] = list(ELEMENT_TYPES_OF[bind])
                    for type_id in entry["types"]:
                        if type_id == "blue":
                            types["blue"] = {
                                **builtin["blue"],
                                "scored_by": {"input": node["id"]},
                                "enter": "map",
                            }
                        else:
                            fields = entry["fields"]
                            values = {
                                k: v
                                for k, v in et.MAZE_VICTIM_VALUES[type_id].items()
                                if k in fields
                            }
                            computed = [k for k in et.MAZE_COMPUTED.get(type_id, ()) if k in fields]
                            types[type_id] = {
                                **builtin[type_id],
                                "scored_by": {
                                    "input": node["id"],
                                    "values": values,
                                    **({"computed": computed} if computed else {}),
                                },
                                "enter": "map",
                            }
                inputs[node["id"]] = entry
            case _:  # count, capped
                if bind in DERIVED_BINDS:
                    inputs[node["id"]] = {"enter": "derived", "derived": DERIVED_BINDS[bind]}
                else:
                    inputs[node["id"]] = {"enter": "panel"}
    # What a league always has on its maps, whether or not a rule reads it.
    for type_id, element_type in builtin.items():
        if type_id in ("checkpoint", "black") and type_id not in types:
            types[type_id] = element_type
    return model.canonical(
        {
            "format": model.FORMAT,
            "version": model.VERSION,
            "graph_hash": model.graph_hash(graph),
            "element_types": list(types.values()),
            "controls": {},
            "inputs": inputs,
            "pages": {},
        }
    )
