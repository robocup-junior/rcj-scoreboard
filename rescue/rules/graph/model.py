"""The stored rule graph: constants, reading, accessors and the content form."""

import copy

FORMAT = "rcj-rule-graph"
VERSION = 1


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


def read(definition) -> dict:
    if not isinstance(definition, dict):
        raise GraphFormatError("The rules are not a rule graph.")
    if definition.get("format") != FORMAT:
        raise GraphFormatError("The rules are not in the rule graph format.")
    version = definition.get("version")
    if not isinstance(version, int) or isinstance(version, bool):
        raise GraphFormatError("The rule graph has no version number.")
    if version > VERSION:
        raise GraphFormatError(
            f"The rule graph is version {version}; this site reads up to version {VERSION}."
        )
    for key in ("nodes", "links"):
        items = definition.get(key)
        if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
            raise GraphFormatError(f"The rule graph's {key} must be a list of objects.")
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


def canonical(graph: dict) -> dict:
    """A deep copy without any node ``pos``: moving a node must not change the content hash."""
    out = copy.deepcopy(graph)
    for n in out.get("nodes", []):
        if isinstance(n, dict):
            n.pop("pos", None)
    return out


def normalize_binds(graph: dict) -> list[str]:
    """Clear each ``binds`` that does not fit its node; one sentence per cleared bind."""
    notes = []
    for n in graph["nodes"]:
        bind = n.get("binds")
        if not bind or _is_input(n):
            continue
        n["binds"] = ""
        notes.append(
            f"“{n.get('label') or n.get('type')}” is not an input, so its link to the judge screen was cleared."
        )
    return notes


def _is_input(n: dict) -> bool:
    from rescue.rules.graph.catalogue import NODE_TYPES

    spec = NODE_TYPES.get(n.get("type"))
    return spec is not None and spec.kind == "input"
