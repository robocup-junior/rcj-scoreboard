"""The rows of a score breakdown that are listed in the map builder and on the judge screen.

The stored breakdown (``core.rule_graph.evaluate``) lists every non-zero calculation. The organizer
ticks the nodes whose score is to be read; the rest are intermediate scores. The ticks are read from
the rule set as it is now, so they reach runs that were scored before. Terms of one sum that share a
label (the stretches between checkpoints) become one row.
"""

from __future__ import annotations

from core.rule_graph import model
from core.rule_graph.evaluate import from_json, to_json


def rows(graph: dict, breakdown: list[dict]) -> list[dict]:
    """``breakdown``'s entries whose node is ticked in ``graph``, in its order. A breakdown of the
    old engine names no nodes, so none of it is listed."""
    ticked = model.shown_nodes(graph)
    if not ticked:
        return []
    sums = {n["id"] for n in graph["nodes"] if n.get("type") in ("add", "sum")}
    term_of = {
        link["from"]["node"]: link["to"]["node"]
        for link in graph["links"]
        if link["to"]["node"] in sums
    }
    out: dict = {}
    for entry in breakdown:
        node_id = entry.get("node")
        if node_id not in ticked:
            continue
        key = (term_of[node_id], entry["label"]) if node_id in term_of else node_id
        if key in out:
            total = from_json(out[key]["value"]) + from_json(entry["value"])
            out[key] = {**out[key], "value": to_json(total)}
        else:
            out[key] = entry
    return list(out.values())
