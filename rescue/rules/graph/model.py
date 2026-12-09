"""The stored rule graph: constants, reading, accessors and the content form."""

import copy
import math

FORMAT = "rcj-rule-graph"
VERSION = 4


class GraphFormatError(ValueError):
    """The definition is not a rule graph this code can read; the message is a plain sentence."""


def empty_graph(league: str, name: str) -> dict:
    return {
        "format": FORMAT,
        "version": VERSION,
        "name": name,
        "league": league,
        "nodes": [
            {
                "id": "final",
                "type": "final",
                "label": "Final score",
                "settings": {},
                "pos": {"x": 700, "y": 200},
            }
        ],
        "links": [],
    }


def is_graph(definition) -> bool:
    return isinstance(definition, dict) and definition.get("format") == FORMAT


def non_finite(data) -> bool:
    """Whether a number anywhere in ``data`` is infinite or not a number (no column holds one)."""
    stack = [data]
    while stack:
        value = stack.pop()
        if isinstance(value, float):
            if not math.isfinite(value):
                return True
        elif isinstance(value, dict):
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)
    return False


def _shape_problem(graph: dict) -> str:
    """A sentence when the graph, a node or a link lacks what the editor itself always writes (or has
    it of the wrong type), else "". the check relies on this."""
    if not all(isinstance(graph.get(k, ""), str) for k in ("league", "name")):
        return "The rule graph's league or name is not text."
    if non_finite(graph["links"]):  # a node's own is named by the check
        return "The rule graph holds a number that is not finite."
    for number, n in enumerate(graph["nodes"], 1):
        settings = n.get("settings", {})
        if not isinstance(n.get("id"), str) or not n["id"]:
            return f"Node {number} has no id."
        if not isinstance(n.get("type"), str):
            return f"Node {number} has no type."
        if not isinstance(settings, dict):
            return f"Node {number} has settings this editor cannot read."
        if not all(isinstance(n.get(k, ""), str) for k in ("label", "binds")):
            return f"Node {number} has a name or link to the judge screen that is not text."
        if not isinstance(n.get("pos", {}), dict):
            return f"Node {number} has no valid position."
    for number, link in enumerate(graph["links"], 1):
        ends = (link.get("from"), link.get("to"))
        if not isinstance(link.get("id"), str) or not isinstance(link.get("type", ""), str):
            return f"Link {number} has no id or its type is not text."
        if not all(
            isinstance(e, dict)
            and isinstance(e.get("node"), str)
            and isinstance(e.get("port"), str)
            for e in ends
        ):
            return f"Link {number} does not say which ports it joins."
        if not isinstance(link.get("settings", {}), dict):
            return f"Link {number} has settings this editor cannot read."
    return ""


def read(definition) -> dict:
    if not isinstance(definition, dict):
        raise GraphFormatError("The rules are not a rule graph.")
    if definition.get("format") != FORMAT:
        raise GraphFormatError("The rules are not in the rule graph format.")
    version = definition.get("version")
    if not isinstance(version, int) or isinstance(version, bool):
        raise GraphFormatError("The rule graph has no version number.")
    if version != VERSION:
        raise GraphFormatError(
            "This rule set is in an older format. Rebuild it in the rule builder."
            if version < VERSION
            else f"The rule graph is version {version}; this site reads version {VERSION}."
        )
    for key in ("nodes", "links"):
        items = definition.get(key)
        if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
            raise GraphFormatError(f"The rule graph's {key} must be a list of objects.")
    if sentence := _shape_problem(definition):
        raise GraphFormatError(sentence)
    return definition


def node(graph: dict, node_id) -> dict | None:
    return next((n for n in graph["nodes"] if n.get("id") == node_id), None)


def _end(link: dict, side: str) -> dict:
    end = link.get(side)
    return end if isinstance(end, dict) else {}


def links_to(graph: dict, node_id, port=None) -> list[dict]:
    return [
        link
        for link in graph["links"]
        if _end(link, "to").get("node") == node_id
        and (port is None or _end(link, "to").get("port") == port)
    ]


def links_from(graph: dict, node_id, port=None) -> list[dict]:
    return [
        link
        for link in graph["links"]
        if _end(link, "from").get("node") == node_id
        and (port is None or _end(link, "from").get("port") == port)
    ]


def canonical(graph) -> object:
    """A deep copy without any node ``pos``: moving a node must not change the content hash. It
    reads nothing, so a stored graph of any shape has one."""
    out = copy.deepcopy(graph)
    nodes = out.get("nodes") if isinstance(out, dict) else None
    for n in nodes if isinstance(nodes, list) else []:
        if isinstance(n, dict):
            n.pop("pos", None)
    return out


def normalize_binds(graph: dict) -> list[str]:
    """Clear each ``binds`` that is unknown for the league or fits another node type; one sentence each."""
    from rescue.rules.adapters.binds import BINDS

    league = BINDS.get(graph.get("league"), {})
    notes = []
    for n in graph["nodes"]:
        bind = n.get("binds")
        if not bind or league.get(bind) == n.get("type"):
            continue
        n["binds"] = ""
        notes.append(
            f"The link of “{n.get('label') or n.get('type')}” to the judge screen was cleared: "
            "it does not fit this node."
        )
    return notes
