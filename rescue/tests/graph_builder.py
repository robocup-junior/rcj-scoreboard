"""Build rule graphs in tests and for the bundled JSON: ``GraphBuilder("line", "Name")``.

The graph starts with its ``final`` node. ``add`` fills catalogue defaults; ``link`` takes the
link type from the source port.
"""

import copy
import json

from rescue.rules import library
from rescue.rules.graph import model
from rescue.rules.graph.catalogue import NODE_TYPES, port_of


def new_node(type: str, node_id: str, *, label: str = "", pos: dict | None = None) -> dict:
    spec = NODE_TYPES[type]
    node = {
        "id": node_id,
        "type": type,
        "label": label or spec.label,
        "settings": copy.deepcopy(spec.defaults),
    }
    if spec.kind == "input":
        node["binds"] = ""
    if pos is not None:
        node["pos"] = pos
    return node


class GraphBuilder:
    def __init__(self, league: str, name: str):
        self.graph = model.empty_graph(league, name)

    def add(self, id, type, label="", *, binds="", pos=None, **settings) -> str:
        node = new_node(type, id, label=label, pos=pos)
        node["settings"].update(settings)
        if "binds" in node:
            node["binds"] = binds
        if pos is None:
            node.pop("pos", None)
        self.graph["nodes"].append(node)
        return id

    def link(self, src: str, dst: str, **link_settings) -> str:
        a_node, a_port = src.split(".", 1)
        b_node, b_port = dst.split(".", 1)
        port = port_of(model.node(self.graph, a_node), a_port)
        link = {
            "id": f"l{len(self.graph['links']) + 1}",
            "type": port.type,
            "from": {"node": a_node, "port": a_port},
            "to": {"node": b_node, "port": b_port},
        }
        if link_settings:
            link["settings"] = link_settings
        self.graph["links"].append(link)
        return link["id"]

    def many(self, sources, dst: str) -> list[str]:
        return [self.link(src, dst) for src in sources]

    def layout(self) -> GraphBuilder:
        """Layered layout: x by longest-path depth times 280, y by order in the layer times 110."""
        depth: dict[str, int] = {}

        def depth_of(node_id: str) -> int:
            if node_id not in depth:
                depth[node_id] = 0  # guards a cycle
                feeders = [
                    link["from"]["node"]
                    for link in self.graph["links"]
                    if link["to"]["node"] == node_id
                ]
                depth[node_id] = 1 + max(map(depth_of, feeders)) if feeders else 0
            return depth[node_id]

        rows: dict[int, int] = {}
        for n in self.graph["nodes"]:
            d = depth_of(n["id"])
            n["pos"] = {"x": d * 280, "y": rows.get(d, 0) * 110}
            rows[d] = rows.get(d, 0) + 1
        return self


def set_node(graph: dict, node_id: str, **settings) -> None:
    """Change settings of one node of a stored graph, in place."""
    model.node(graph, node_id)["settings"].update(settings)


def bundled(name: str) -> dict:
    """A copy of one bundled rule graph, by rule set name."""
    entries = json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
    return copy.deepcopy(next(e["definition"] for e in entries if e["name"] == name))
