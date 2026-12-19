"""The Flow tab's graphs on the rule graph editor (``static/js/rule_graph_*.js``).

The editor asks the server three things: the palette (kinds of node, with their ports and the kinds of
link), a ``check`` of the posted graph (ports, a line under each node's title, the problems of the
designer's Checks that sit on a node) and ``connect`` (whether a wire may be made). A flow
(``doc["flows"][key]``, :mod:`rescue.judge.flows`) is ``{nodes, links}`` with ``{id, type, x, y, ...}``
and ``{from, to}``; the editor's graph holds the same flow as nodes ``{id, type, label, pos, settings}``
(``settings`` is the flow node without id and position) and links ``{id, type, from, to}``. The browser
(``designer_flow_graph.js``) turns one into the other; nothing here reads or writes a stored screen.
:func:`handle` answers the editor's form posts; the designer's data views call it.
"""

from __future__ import annotations

import json

from rescue.judge import flows

#: The kinds of link the editor lists in its legend: what a node gives and what another takes.
LINK_TYPES = {
    "flow": {"label": "Loop", "color": "#24527a"},
    "val": {"label": "Value", "color": "#b54213"},
    "bool": {"label": "Yes / no", "color": "#8a5a00"},
}
COLOR = {
    "loop": "#24527a",
    "src": "#b54213",
    "logic": "#8a5a00",
    "act": "#15803d",
    "score": "#4d0b18",
}
SCORE = ("set", "add", "raise")
#: What a node gives (``OUT``: kind, label) and takes (``IN``: kinds, label, how many links at most).
OUT = {
    "loop": ("flow", "each"),
    "src": ("val", "value"),
    "cond": ("bool", "then"),
    "cmp": ("bool", "then"),
    "and": ("bool", "then"),
    "or": ("bool", "then"),
    "not": ("bool", "then"),
}
IN = {
    "cond": (("val",), "value", 1),
    "cmp": (("val",), "value", 1),
    "and": (("bool",), "all", None),
    "or": (("bool",), "any", None),
    "not": (("bool",), "input", 1),
    "act": (("bool", "flow"), "when", None),
}
NODE_KIND = {
    "loop": "Loop · from the map",
    "src": "Source",
    "cond": "Logic · is / is not",
    "cmp": "Logic · compare",
    "and": "Logic · and",
    "or": "Logic · or",
    "not": "Logic · not",
}

_SOURCES = [
    ("src_answer", "Block answer", {"type": "src", "key": "answer"}),
    ("src_other", "Answer in another group", {"type": "src", "key": "answer", "other": True}),
    ("src_m_kind", "This tile's kind", {"type": "src", "key": "m_kind"}),
    ("src_m_zone", "Stretch holds the zone", {"type": "src", "key": "m_zone"}),
    ("src_m_victims", "Victims on the map", {"type": "src", "key": "m_victims"}),
    ("src_m_linear", "Tile is linear / floating", {"type": "src", "key": "m_linear"}),
    ("src_r_clock", "Clock running", {"type": "src", "key": "r_clock"}),
    ("src_r_left", "Time left", {"type": "src", "key": "r_left"}),
    ("src_r_round", "Round number", {"type": "src", "key": "r_round"}),
    ("src_r_last", "Last stretch", {"type": "src", "key": "r_last"}),
]
#: ``(group, colour, [(type key, label, blurb, flow node defaults)])``; the order is the palette's.
GROUPS = [
    (
        "Loop",
        COLOR["loop"],
        [
            (
                "loop",
                "Loop over the map",
                "Starts the Run flow: goes through the stretches or tiles of the map, or runs once.",
                {"type": "loop", "over": "stretches", "until": "end"},
            )
        ],
    ),
    (
        "Source",
        COLOR["src"],
        [
            (
                key,
                label,
                "A value the flow reads: a block's answer, a fact of the map or of the run.",
                d,
            )
            for key, label, d in _SOURCES
        ],
    ),
    (
        "Logic",
        COLOR["logic"],
        [
            (
                "cond",
                "is / is not",
                "Yes when a choice is (or is not) a value.",
                {"type": "cond", "op": "is"},
            ),
            (
                "cmp",
                "compare",
                "Yes when a number compares to N.",
                {"type": "cmp", "op": "≥", "n": 1},
            ),
            ("and", "and", "Yes when every input is yes.", {"type": "and"}),
            ("or", "or", "Yes when any input is yes.", {"type": "or"}),
            ("not", "not", "Yes when its input is no.", {"type": "not"}),
        ],
    ),
    (
        "Screen action",
        COLOR["act"],
        [
            (
                f"act_{do}",
                label,
                "Changes the screen when it is true. No score effect.",
                {"type": "act", "do": do, **extra},
            )
            for do, label, extra in (
                ("show", "Show", {}),
                ("hide", "Hide", {}),
                ("enable", "Enable", {}),
                ("disable", "Disable", {}),
                ("switch", "Switch group", {"scope": "tile"}),
                ("advance", "Advance", {}),
                ("back", "Go back", {}),
            )
        ],
    ),
    (
        "Score action",
        COLOR["score"],
        [
            (
                f"act_{do}",
                label,
                "Changes the score when it is true.",
                {"type": "act", "do": do, "n": n},
            )
            for do, label, n in (
                ("set", "Set to N", 3),
                ("add", "Add N", 1),
                ("raise", "Raise to at least N", 3),
            )
        ],
    ),
]


def is_score(settings: dict) -> bool:
    return settings.get("type") == "act" and settings.get("do") in SCORE


def ports_of(settings: dict) -> list[dict]:
    """The ports of a flow node (``settings`` is the flow node): ``in`` and ``out``, each with the kinds it takes or gives."""
    base = settings.get("type")
    found = []
    if base in IN:
        kinds, label, most = IN[base]
        found.append(
            {
                "id": "in",
                "dir": "in",
                "type": kinds[0],
                "kinds": list(kinds),
                "label": label,
                "min": 1,
                "max": most,
            }
        )
    if base in OUT:
        kind, label = OUT[base]
        found.append(
            {
                "id": "out",
                "dir": "out",
                "type": kind,
                "kinds": [kind],
                "label": label,
                "min": 0,
                "max": None,
            }
        )
    return found


def palette() -> dict:
    """``RuleGraph.palette``: ``{groups, types, linkTypes}``. A type key names one palette button; its ``defaults`` are the
    flow node a click adds."""
    types = {}
    for group, color, items in GROUPS:
        for key, label, blurb, defaults in items:
            score = is_score(defaults)
            types[key] = {
                "label": label,
                "color": COLOR["score"] if score else color,
                "kind": "calc",
                "group": group,
                "blurb": blurb,
                "defaults": defaults,
                "ports": ports_of(defaults),
            }
    return {"groups": [g for g, _, _ in GROUPS], "types": types, "linkTypes": LINK_TYPES}


def kind_text(settings: dict) -> str:
    base = settings.get("type")
    if base == "act":
        return "Score action" if is_score(settings) else "Screen action"
    text = NODE_KIND.get(base, "")
    if base == "src":
        key = str(settings.get("key", ""))
        text += (
            " · block answer"
            if key == "answer"
            else " · map fact"
            if key.startswith("m_")
            else " · run fact"
        )
    return text


def _settings(node: dict) -> dict:
    found = node.get("settings")
    return found if isinstance(found, dict) else {}


def _nodes(graph: dict) -> dict[str, dict]:
    return {
        n["id"]: _settings(n) for n in graph.get("nodes", []) if isinstance(n, dict) and "id" in n
    }


def problems(found_checks: list[dict], key: str) -> list[dict]:
    """The designer's Checks that sit on a node of flow ``key`` (``sel`` = ``node:<key>:<id>``) as the editor's problems."""
    out = []
    for check in found_checks:
        kind, _, rest = (check.get("sel") or "").partition(":")
        flow_key, _, node_id = rest.partition(":")
        if kind != "node" or flow_key != key or not node_id:
            continue
        out.append(
            {
                "level": "error" if check["level"] == "must" else "note",
                "message": check["text"],
                "nodes": [node_id],
                "links": [],
                "code": "flow-check",
            }
        )
    return out


def check(graph: dict, key: str, found_checks: list[dict]) -> dict:
    """The editor's ``check`` answer for ``graph``: ports, the line under each title, a summary on score actions."""
    nodes = _nodes(graph)
    return {
        "problems": problems(found_checks, key),
        "ports": {nid: ports_of(s) for nid, s in nodes.items()},
        "row_nodes": [],
        "summaries": {
            nid: "changes scores" if is_score(s) else "no score effect"
            for nid, s in nodes.items()
            if s.get("type") == "act"
        },
        "type_lines": {nid: kind_text(s) for nid, s in nodes.items()},
        "changes": [],
    }


def locked(graph: dict) -> set[str]:
    """The nodes of a library template that its rule set owns: score actions and everything upstream of them."""
    links = graph.get("links", [])
    found: set[str] = set()
    todo = [nid for nid, s in _nodes(graph).items() if is_score(s)]
    while todo:
        nid = todo.pop()
        if nid in found:
            continue
        found.add(nid)
        todo += [link["from"]["node"] for link in links if link["to"]["node"] == nid]
    return found


def _source_kind(settings: dict) -> str | None:
    source = flows.SOURCES.get(settings.get("key", ""))
    return source["type"] if source else None


def connect(graph: dict, wanted: dict, *, library: bool) -> dict:
    """May the output port ``wanted["from_node"]``/``from_port`` be wired to the input ``to_node``/``to_port``? ``{"ok": True}`` or ``{"ok": False, "reason"}``."""
    nodes = _nodes(graph)
    a, b = nodes.get(wanted.get("from_node")), nodes.get(wanted.get("to_node"))
    if a is None or b is None or a is b:
        return _no("Wire an output port to an input port of another node.")
    if wanted.get("from_port") != "out" or wanted.get("to_port") != "in":
        return _no("Wire an output port to an input port.")
    out, port = OUT.get(a.get("type")), IN.get(b.get("type"))
    if out is None:
        return _no("An action has nothing to connect to.")
    if port is None or out[0] not in port[0]:
        return _no(_why_not(a))
    if a["type"] == "src" and b["type"] == "cond" and _source_kind(a) != "enum":
        return _no(_why_not(a))
    if a["type"] == "src" and b["type"] == "cmp" and _source_kind(a) != "num":
        return _no(_why_not(a))
    taken = [link for link in graph.get("links", []) if link["to"]["node"] == wanted["to_node"]]
    if any(link["from"]["node"] == wanted["from_node"] for link in taken):
        return _no("Those two are already wired.")
    if port[2] is not None and len(taken) >= port[2]:
        return _no("That input already has a link. Remove it first.")
    if library and wanted["to_node"] in locked(graph):
        return _no("Score actions belong to the rule set: edit them on a stage.")
    return {"ok": True}


def _no(reason: str) -> dict:
    return {"ok": False, "reason": reason}


def _why_not(a: dict) -> str:
    base = a.get("type")
    if base == "loop":
        return "A loop connects to an action."
    if base == "src":
        return "A source connects to a logic node: is / is not for a choice, compare for a number."
    return "A logic node connects to another logic node (and, or, not) or to an action."


def _read_graph(text) -> dict:
    graph = json.loads(text)
    nodes, links = graph["nodes"], graph["links"]
    if len(nodes) > flows.MAX_NODES or len(links) > flows.MAX_LINKS:
        raise ValueError("too large")
    for n in nodes:
        str(n["id"])
    for link in links:
        str(link["from"]["node"]), str(link["to"]["node"])
    return graph


def handle(post, checks_of, *, library: bool = False) -> tuple[dict, int]:
    """The editor's form post (``post``: ``action``, ``graph``, and for a check the ``flow`` key and the designer's ``payload``)
    as ``(answer, status)``. ``checks_of(payload)`` is the designer's Checks of that draft (``[]`` when it is refused)."""
    try:
        graph = _read_graph(post.get("graph"))
        action = post.get("action")
        if action == "connect":
            wanted = {k: post.get(k) for k in ("from_node", "from_port", "to_node", "to_port")}
            return connect(graph, wanted, library=library), 200
        if action == "check":
            payload = json.loads(post.get("payload") or "{}")
            found = checks_of(payload) if isinstance(payload, dict) else []
            return check(graph, str(post.get("flow", "")), found), 200
    except ValueError, KeyError, TypeError, RecursionError:
        pass
    return {"error": "That request could not be read."}, 400
