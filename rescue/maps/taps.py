"""What the judge taps on a map: the element types the rules read from it with their placed counts,
the Line stretches, and the Maze victims with the points each pays on its computed tile type.

Read only: the left card of the map builder. Pure functions of an editor definition (:mod:`rescue.maps.legacy_editor`), the
layout and the graph of the stage's rule set.
"""

from __future__ import annotations

from contextlib import suppress

from rescue.judge.rows import line_stretches, maze_victims
from rescue.maps import elements, legacy_editor
from rescue.rules.graph import model as graph_model
from rescue.rules.graph.evaluate import NodeError, evaluate
from rescue.rules.layout import element_types, model


def tapped_types(definition: dict, layout: dict, kind: str) -> list[dict]:
    """The types a judge taps on the map (scored by an input and entered on the map), each with
    how many placements the map holds. Counts come from the tile fields or ``elements``."""
    return [
        {**t, "count": elements.count(definition, kind, t)}
        for t in layout["element_types"]
        if t.get("scored_by") and t.get("enter") == "map"
    ]


def _row(layout: dict, node: dict, type_: dict, state: str, linear: bool) -> dict:
    """A victims row with only this victim identified: what the map gives it and the judge's tap."""
    entry = layout["inputs"].get(node["id"], {}).get("fields", {})
    assigned = type_["scored_by"].get("values") or {}
    row = {}
    for field in (node.get("settings") or {}).get("fields", []):
        key = field["key"]
        if key in assigned:
            row[key] = assigned[key]
        elif key == "state":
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
    types = model.element_types(layout)
    nodes = {n["id"]: n for n in graph["nodes"]}
    cache: dict = {}
    baseline = None
    with suppress(NodeError, graph_model.GraphFormatError):
        baseline = evaluate(graph, {}).score

    def points(row, linear):
        type_ = types.get(row["type"])
        node = nodes.get((type_ or {}).get("scored_by", {}).get("input"))
        if baseline is None or node is None or node["type"] != "list":
            return None
        key = (node["id"], type_["id"], row["state"], linear)
        if key not in cache:
            try:
                value = {node["id"]: [_row(layout, node, type_, row["state"], linear)]}
                cache[key] = evaluate(graph, value).score - baseline
            except NodeError, graph_model.GraphFormatError:
                cache[key] = None
        return cache[key]

    rows = []
    for r in victims:
        own, other = points(r, r["linear"]), points(r, not r["linear"])
        name = types[r["type"]]["name"] if r["type"] in types else r["id"].split("@")[0]
        rows.append(
            {
                **r,
                "name": name,
                "tile_kind": "Linear" if r["linear"] else "Floating",
                "points": own,
                "other_points": other,
            }
        )
    return rows


def judge_taps(
    definition: dict, layout: dict, graph: dict, kind: str, *, entry: bool = False
) -> dict:
    """The card: ``{"types": [...], "stretches": [...] | None, "victims": [...] | None}``."""
    document = legacy_editor.from_editor(definition)
    types = element_types.types_in_force(kind, layout["element_types"])
    return {
        "types": tapped_types(definition, layout, kind),
        "stretches": [
            {**s, "tiles": max(s["tiles"], 0)} for s in line_stretches(document, entry=entry)
        ]
        if kind == elements.LINE
        else None,
        "victims": victim_points(
            graph,
            layout,
            [
                {
                    **r,
                    "tile": legacy_editor.lattice_key(r["tile"]),
                    "edge": legacy_editor.CMS_SIDE[r["edge"]],
                }
                for r in maze_victims(document, types)
            ],
        )
        if kind == elements.MAZE
        else None,
    }
