"""The rows of a score breakdown that give points, for the judge's Review and the captain.

The stored breakdown (``core.rule_graph.evaluate``) lists every non-zero calculation, counts and
branches that did not score included. These are the ones the final score is built from, found by
walking the graph back from it: a count that only feeds a price times count, and a branch an *if*,
*max* or *min* did not take, are left out, as is a step that only passes its one input on. Terms of
one sum that share a label (the stretches between checkpoints) become one row.
"""

from __future__ import annotations

from core.rule_graph import model
from core.rule_graph.evaluate import from_json, to_json

#: Node types whose inputs are themselves points (every other node is a row with nothing under it).
_CARRIES = {"add", "sum", "multiply", "max", "min", "if", "round"}


def rows(graph: dict, breakdown: list[dict]) -> list[dict]:
    """``breakdown``'s entries that give points under ``graph``, in its order. A breakdown of the
    old engine, which names no nodes, is returned as it is."""
    noted = {e["node"]: e for e in breakdown if "node" in e}
    if not noted:
        return breakdown
    graph = model.read(graph)
    nodes = {n["id"]: n for n in graph["nodes"]}
    feeds: dict[str, list[dict]] = {}
    for link in graph["links"]:
        feeds.setdefault(link["to"]["node"], []).append(link["from"])
    kept: dict[str, str | None] = {}  # node id -> the node it is a term of
    seen: set[str] = set()
    priced: dict[str, bool] = {}

    def _priced(node_id: str) -> bool:
        """Whether ``node_id`` holds points: a price times something lies in it, as opposed to a
        count, which only says how many times a price applies."""
        if node_id not in priced:
            priced[node_id] = False  # a circle ends here
            sources = _sources(node_id) if nodes[node_id]["type"] in _CARRIES else []
            priced[node_id] = (
                nodes[node_id]["type"] == "multiply"
                and any(nodes[s]["type"] == "number" for s in sources)
            ) or any(_priced(s) for s in sources)
        return priced[node_id]

    def _sources(node_id: str) -> list[str]:
        """The nodes that feed ``node_id``, looking through the rounds, which are never listed."""
        found = []
        for source in (link["node"] for link in feeds.get(node_id, [])):
            through = nodes[source]["type"] == "round"
            found += _sources(source) if through else [source]
        return found

    def walk(node_id: str, parent: str | None) -> None:
        entry = noted.get(node_id)
        kind = nodes[node_id]["type"]
        sources = _sources(node_id) if kind in _CARRIES else []
        if kind == "round":  # the breakdown never lists one: look at what it rounds
            for source in sources:
                walk(source, parent)
        if entry is None or node_id in seen:
            return
        seen.add(node_id)
        if kind == "multiply" and any(nodes[s]["type"] == "number" for s in sources):
            sources = [s for s in sources if _priced(s)]  # a price times a count: not points
        live = [s for s in sources if s in noted]
        if kind in ("max", "min", "if"):
            # one of two that tie: only one of them is what was taken
            live = [s for s in live if noted[s]["value"] == entry["value"]][:1]
        elif kind == "multiply":
            live = [s for s in live if noted[s]["value"] != 1]
        for source in live:
            walk(source, node_id)
        if not (len(live) == 1 and noted[live[0]]["value"] == entry["value"]):
            kept[node_id] = parent

    for node in nodes.values():
        if node["type"] == "final":
            for link in graph["links"]:
                if link["to"] == {"node": node["id"], "port": "score"}:
                    walk(link["from"]["node"], node["id"])

    out: dict[tuple, dict] = {}
    for entry in breakdown:
        node_id = entry.get("node")
        if node_id not in kept:
            continue
        key = (kept[node_id], entry["label"])
        if key in out:
            total = from_json(out[key]["value"]) + from_json(entry["value"])
            out[key] = {**out[key], "value": to_json(total)}
        else:
            out[key] = entry
    return list(out.values())
