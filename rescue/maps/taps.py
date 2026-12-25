"""What the judge taps on a map: the inputs the rules read from it with their placed counts, the
Line stretches, and the Maze victims with the points each pays on its computed tile type.

Read only: the left card of the map builder. Pure functions of a map document
(:mod:`rescue.maps.format`) and the graph of the stage's rule set.
"""

from __future__ import annotations

from contextlib import suppress

from core.rule_graph import model as graph_model
from core.rule_graph.evaluate import NodeError, evaluate
from rescue.judge.rows import line_stretches, maze_victims
from rescue.maps import elements
from rescue.maps import model as map_model
from rescue.rules.layout.model import inputs_of

TAPPED_COLOUR = "#6b7280"


def _count(doc: dict, input_id: str) -> int:
    """How many placements feed ``input_id`` (a count stands for that many; Line: the links of the
    placed tiles' designs too)."""
    placed = map_model.elements_for(doc, input_id)
    if doc["league"] != elements.LINE:
        return len(placed)
    designs = doc["tile_set"]["designs"]
    return sum(map(map_model.count_of, placed)) + sum(
        link["count"]
        for t in doc["tiles"]
        for link in designs[t["design"]]["links"]
        if link["input"] == input_id
    )


def tapped_inputs(doc: dict, graph: dict) -> list[dict]:
    """The inputs a judge taps on the map (entered on it), each with how many placements feed it:
    ``{"id", "name", "symbol", "colour", "count"}`` in the graph's order."""
    types = map_model.types(doc)
    inputs = inputs_of(graph)
    out = []
    for node in graph["nodes"]:
        spec = inputs.get(node["id"], {})
        if spec.get("enter") != "map" and spec.get("rows") != "element":
            continue
        name = str(node.get("label") or node["id"])
        feeding = [t for t in types.values() if (t["link"] or {}).get("input") == node["id"]]
        out.append(
            {
                "id": node["id"],
                "name": name,
                "symbol": "".join(c for c in name.upper() if c.isalnum())[:3],
                "colour": feeding[0]["colour"] if feeding else TAPPED_COLOUR,
                "count": _count(doc, node["id"]),
            }
        )
    return out


def _row(sides: dict, node: dict, victim: dict, state: str, linear: bool) -> dict:
    """A victims row with only this victim identified: what the map gives it and the judge's tap
    (``sides``: who fills each field)."""
    row = {}
    for field in (node.get("settings") or {}).get("fields", []):
        key = field["key"]
        if key in victim["values"]:
            row[key] = victim["values"][key]
        elif key == "state":
            row[key] = state
        elif sides.get(key) == "map-computed":
            row[key] = "linear" if linear else "floating"
        elif sides.get(key) == "judge-on-map":
            row[key] = True
    return row


def victim_points(graph: dict, victims: list[dict]) -> list[dict]:
    """``victims`` (``rescue.judge.rows.maze_victims``) with ``points`` (what the graph pays for that
    victim alone on the tile type the walls give it, minus an empty run) and ``other_points`` (on the
    other tile type). None when the graph can't say, so the card shows nothing, not a wrong number."""
    nodes, inputs = {n["id"]: n for n in graph["nodes"]}, inputs_of(graph)
    cache: dict = {}
    baseline = None
    with suppress(NodeError, graph_model.GraphFormatError):
        baseline = evaluate(graph, {}).score

    def points(row, linear):
        node = nodes.get(row["input"])
        if baseline is None or node is None or node["type"] != "list":
            return None
        key = (node["id"], row["type"], row["state"], linear)
        if key not in cache:
            try:
                sides = inputs[node["id"]]["fields"]
                value = {node["id"]: [_row(sides, node, row, row["state"], linear)]}
                cache[key] = evaluate(graph, value).score - baseline
            except NodeError, graph_model.GraphFormatError:
                cache[key] = None
        return cache[key]

    rows = []
    for r in victims:
        own, other = points(r, r["linear"]), points(r, not r["linear"])
        rows.append(
            {
                **r,
                "edge": r["wall"],
                "tile_kind": "Linear" if r["linear"] else "Floating",
                "points": own,
                "other_points": other,
            }
        )
    return rows


def judge_taps(definition: dict, graph: dict, *, entry: bool = False) -> dict:
    """The card: ``{"types": [...], "stretches": [...] | None, "victims": [...] | None}`` of a map
    document."""
    types = tapped_inputs(definition, graph)
    if definition["league"] == elements.MAZE:
        return {
            "types": types,
            "stretches": None,
            "victims": victim_points(graph, maze_victims(definition)),
        }
    zoned, zone_stretch = map_model.has_zone(definition), map_model.evacuation_lop_index(definition)
    return {
        "types": types,
        "stretches": [
            {**s, "tiles": max(s["tiles"], 0), "evacuation": zoned and n == zone_stretch}
            for n, s in enumerate(line_stretches(definition, entry=entry))
        ],
        "victims": None,
    }
