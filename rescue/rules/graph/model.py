"""The stored rule graph: constants, reading, accessors and the content form."""

import copy

FORMAT = "rcj-rule-graph"
VERSION = 2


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
    return _upgrade(definition) if version < VERSION else definition


def _upgrade(graph: dict) -> dict:
    """An in-memory copy of a version 1 graph in today's shape: ``tickMap`` is ``ticks``, and the
    map-item settings (``mapItem``, a list's ``rows`` source, a list field's ``by``) are gone."""
    out = copy.deepcopy(graph)
    out["version"] = VERSION
    for n in out["nodes"]:
        settings = n.get("settings")
        if n.get("type") == "tickMap":
            n["type"] = "ticks"
        if not isinstance(settings, dict):
            continue
        settings.pop("mapItem", None)
        if n.get("type") == "list":
            settings.pop("rows", None)
            fields = settings.get("fields")
            for f in fields if isinstance(fields, list) else []:
                if isinstance(f, dict):
                    f.pop("by", None)
    return out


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
    """A deep copy (in today's version) without any node ``pos``: moving a node must not change
    the content hash."""
    out = copy.deepcopy(read(graph))
    for n in out.get("nodes", []):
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
