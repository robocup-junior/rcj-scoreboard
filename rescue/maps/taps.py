"""What the judge taps on a map: the inputs the rules read from it with their placed counts, the
Line stretches, and the Maze victims with the points each pays on its computed tile type.

Read only: the left card of the map builder. Pure functions of a map document
(:mod:`rescue.maps.format`), the layout and the graph of the stage's rule set.
"""

from __future__ import annotations

from contextlib import suppress

from core.rule_graph import model as graph_model
from core.rule_graph.evaluate import NodeError, evaluate
from rescue.elements import options as element_options
from rescue.judge.rows import line_stretches, maze_victims
from rescue.maps import elements
from rescue.maps import model as map_model

TAPPED_COLOUR = "#6b7280"


def read_on_map(spec: dict, node: dict) -> bool:
    return spec.get("enter") == "map" or (node["type"] == "list" and spec.get("rows") == "element")


def _count(doc: dict, input_id: str, league: str) -> int:
    """How many placements feed ``input_id`` (a count stands for that many; Line: the links of the
    placed tiles' designs too)."""
    matched = map_model.elements_for(doc, input_id)
    if league != elements.LINE:
        types = map_model.types(doc)
        options = (element_options.option_of(types[e["type"]], e) for e in matched)
        return sum(not (o and o["none"]) for o in options)
    placed = sum(map_model.count_of(e) for e in matched)
    designs = doc["tile_set"]["designs"]
    return placed + sum(
        link["count"]
        for t in doc["tiles"]
        for link in designs[t["design"]]["links"]
        if link["input"] == input_id
    )


def tapped_inputs(doc: dict, layout: dict, graph: dict, league: str) -> list[dict]:
    """The inputs a judge taps on the map (entered on it), each with how many placements feed it:
    ``{"id", "name", "symbol", "colour", "count"}`` in the graph's order."""
    types = map_model.types(doc)
    out = []
    for node in graph["nodes"]:
        spec = layout["inputs"].get(node["id"])
        if not spec or node.get("type") not in ("ticks", "list") or not read_on_map(spec, node):
            continue
        name = str(node.get("label") or node["id"])
        feeding = [t for t in types.values() if (t["link"] or {}).get("input") == node["id"]]
        out.append(
            {
                "id": node["id"],
                "name": name,
                "symbol": "".join(c for c in name.upper() if c.isalnum())[:3],
                "colour": feeding[0]["colour"] if feeding else TAPPED_COLOUR,
                "count": _count(doc, node["id"], league),
            }
        )
    return out


def _row(layout: dict, node: dict, victim: dict, state: str, linear: bool) -> dict:
    """A victims row with only this victim identified: what the map gives it and the judge's tap."""
    entry = layout["inputs"].get(node["id"], {}).get("fields", {})
    row = {}
    for field in (node.get("settings") or {}).get("fields", []):
        key = field["key"]
        if key in victim["values"]:
            row[key] = victim["values"][key]
        elif key == "state" and state is not None:
            row[key] = state
        elif entry.get(key) == "map-computed":
            row[key] = "linear" if linear else "floating"
        elif entry.get(key) == "judge-on-map":
            row[key] = True
    return row


def victim_points(graph: dict, layout: dict, victims: list[dict]) -> list[dict]:
    """``victims`` (``rescue.judge.rows.maze_victims``) with ``points`` (what the graph pays for that
    victim alone on the tile type the walls give it, minus an empty run) and ``other_points`` (on the
    other tile type). None when the graph can't say, so the card shows nothing, not a wrong number."""
    nodes = {n["id"]: n for n in graph["nodes"]}
    cache: dict = {}
    baseline = None
    with suppress(NodeError, graph_model.GraphFormatError):
        baseline = evaluate(graph, {}).score

    def points(row, linear):
        node = nodes.get(row["input"])
        if baseline is None or node is None or node["type"] != "list":
            return None
        values = tuple(sorted(row["values"].items()))
        key = (node["id"], row["type"], row["state"], values, linear)
        if key not in cache:
            try:
                value = {node["id"]: [_row(layout, node, row, row["state"], linear)]}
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


def judge_taps(
    definition: dict, layout: dict, graph: dict, kind: str, *, entry: bool = False
) -> dict:
    """The card: ``{"types": [...], "stretches": [...] | None, "victims": [...] | None}`` of a map
    document."""
    types = tapped_inputs(definition, layout, graph, kind)
    zoned, zone_stretch = map_model.has_zone(definition), map_model.evacuation_lop_index(definition)
    if kind == elements.MAZE:
        return {
            "types": types,
            "stretches": None,
            "victims": victim_points(graph, layout, maze_victims(definition)),
        }
    return {
        "types": types,
        "stretches": [
            {**s, "tiles": max(s["tiles"], 0), "evacuation": zoned and n == zone_stretch}
            for n, s in enumerate(line_stretches(definition, entry=entry))
        ],
        "victims": None,
    }
