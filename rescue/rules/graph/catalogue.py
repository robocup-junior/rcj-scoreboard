"""Node types, link types, ports and the wiring rules. Ported from the spike's graph-engine.js."""

import copy
from dataclasses import dataclass, field

from rescue.rules.graph import model


@dataclass(frozen=True)
class LinkType:
    label: str
    color: str


@dataclass(frozen=True)
class Port:
    id: str
    dir: str  # "in" | "out"
    type: str
    label: str
    min: int = 0
    max: int | None = None  # None: unbounded


@dataclass(frozen=True)
class NodeType:
    type: str
    kind: str  # input | calc | final
    label: str
    group: str
    blurb: str
    color: str
    defaults: dict = field(default_factory=dict)
    ports: object = None  # callable(node) -> list[Port]


LINK_TYPES = {
    "points": LinkType("Points", "#f26223"),
    "count": LinkType("Count", "#2f6fb3"),
    "yesno": LinkType("Yes / no", "#15803d"),
    "factor": LinkType("Multiplier factor", "#7a3fb0"),
    "list": LinkType("List of rows", "#a8740a"),
    "time": LinkType("Time", "#6b6361"),
}


def _in(id, type, label, min=1, max=1):
    return Port(id, "in", type, label, min, max)


def _out(id, type, label):
    return Port(id, "out", type, label, 0, None)


def _carries(node):
    return (node.get("settings") or {}).get("carries") or "points"


def _setting(node, key):
    settings = node.get("settings")
    return settings.get(key) if isinstance(settings, dict) else None


def _factor_list_ports(n):
    less = _setting(n, "lessMilli")
    needed = _setting(n, "deadAfterLive")
    return [
        _in("entries", "list", "entries"),
        _in("less", "count", "less per count", 1 if isinstance(less, int) and less > 0 else 0, 1),
        _in("needed", "count", "live victims needed", 1 if needed else 0, 1),
        _out("factor", "factor", "factor"),
    ]


INPUT_COLOR, POINTS, COUNT, YESNO, FACTOR, ROUND = (
    "#2f6fb3",
    "#f26223",
    "#2f6fb3",
    "#15803d",
    "#7a3fb0",
    "#8a5a00",
)

NODE_TYPES: dict[str, NodeType] = {}


def _def(type, kind, label, group, blurb, color, defaults, ports):
    NODE_TYPES[type] = NodeType(type, kind, label, group, blurb, color, defaults, ports)


# Inputs: output only. A run maps the node id to the judge's value.
_def(
    "tick",
    "input",
    "Tick",
    "Input",
    "A yes/no the judge ticks once per run.",
    INPUT_COLOR,
    {},
    lambda n: [_out("value", "yesno", "yes / no")],
)
_def(
    "tickMap",
    "input",
    "Ticks on the map",
    "Input",
    "One tick for each map item of a kind; gives how many were ticked.",
    INPUT_COLOR,
    {"mapItem": "", "countAs": "one", "perRun": False},
    lambda n: [_out("ticked", "count", "ticked")],
)
_def(
    "count",
    "input",
    "Count",
    "Input",
    "A whole number, open-ended or with limits.",
    INPUT_COLOR,
    {"min": 0, "max": None},
    lambda n: [_out("count", "count", "count")],
)
_def(
    "capped",
    "input",
    "Capped count",
    "Input",
    'A 0..N picker, e.g. "attempts, up to 3".',
    INPUT_COLOR,
    {"max": 3},
    lambda n: [_out("count", "count", "count")],
)
_def(
    "list",
    "input",
    "List",
    "Input",
    "Rows with fields (stretches, victims, rescue order…).",
    INPUT_COLOR,
    {"rows": {"from": "judge", "what": "rows"}, "fields": []},
    lambda n: [_out("rows", "list", "rows")],
)
_def(
    "time",
    "input",
    "Time",
    "Input",
    "The run time in seconds (tie-break), with an optional limit.",
    INPUT_COLOR,
    {"limit": None},
    lambda n: [_out("time", "time", "seconds")],
)

# Calculation nodes
_def(
    "fixed",
    "calc",
    "Fixed points",
    "Calculation",
    "A constant number of points.",
    POINTS,
    {"points": 5},
    lambda n: [_out("points", "points", "points")],
)
_def(
    "pointsPer",
    "calc",
    "Points per",
    "Calculation",
    "Points each times a count.",
    POINTS,
    {"points": 10},
    lambda n: [_in("count", "count", "count"), _out("points", "points", "points")],
)
_def(
    "table",
    "calc",
    "Table per row",
    "Calculation",
    "Points looked up for each row of a list: by category, attempt, quantity, or per tile by attempt.",
    POINTS,
    {
        "lookup": "category",
        "rowsWhere": "",
        "by": [],
        "field": "",
        "table": {},
        "capField": "",
        "totalCap": None,
        "tilesField": "",
        "attemptsField": "",
    },
    lambda n: [
        _in("rows", "list", "rows"),
        _out("points", "points", "points"),
        _out("units", "count", "rows counted"),
    ],
)
_def(
    "rowCount",
    "calc",
    "Count rows",
    "Calculation",
    "How many rows are ticked, are a first visit, or the sum of a field.",
    COUNT,
    {"mode": "ticked", "field": ""},
    lambda n: [_in("rows", "list", "rows"), _out("count", "count", "count")],
)
_def(
    "sum",
    "calc",
    "Sum",
    "Calculation",
    "Adds points (or counts) together.",
    POINTS,
    {"carries": "points"},
    lambda n: [_in("terms", _carries(n), "terms", 1, None), _out("out", _carries(n), "sum")],
)
_def(
    "bonus",
    "calc",
    "Bonus",
    "Calculation",
    "A fixed part plus what is wired in.",
    YESNO,
    {"constant": 0},
    lambda n: [_in("terms", "points", "plus", 0, None), _out("points", "points", "bonus")],
)
_def(
    "deduction",
    "calc",
    "Deduction",
    "Calculation",
    "Takes points off for each count.",
    "#b3261e",
    {"pointsOff": 5},
    lambda n: [_in("count", "count", "count"), _out("points", "points", "minus points")],
)
_def(
    "compare",
    "calc",
    "Compare",
    "Calculation",
    "Yes when a number is above / at least a limit.",
    YESNO,
    {"carries": "points", "op": "gt", "limit": 0},
    lambda n: [_in("value", _carries(n), "value"), _out("result", "yesno", "yes / no")],
)
_def(
    "condition",
    "calc",
    "Only counts if",
    "Calculation",
    "Passes the value only if the yes/no inputs hold; otherwise a fallback.",
    YESNO,
    {"carries": "points", "mode": "all", "otherwise": 0},
    lambda n: [
        _in("value", _carries(n), "value"),
        _in("if", "yesno", "only if", 1, None),
        _out("out", _carries(n), "value if it holds"),
    ],
)
_def(
    "floor",
    "calc",
    "Floor (lowest)",
    "Calculation",
    "Never lower than a value.",
    ROUND,
    {"value": 0},
    lambda n: [_in("in", "points", "points"), _out("out", "points", "points")],
)
_def(
    "ceiling",
    "calc",
    "Ceiling (highest)",
    "Calculation",
    "Never higher than a value.",
    ROUND,
    {"value": 1000},
    lambda n: [_in("in", "points", "points"), _out("out", "points", "points")],
)
_def(
    "rounding",
    "calc",
    "Rounding",
    "Calculation",
    "Rounds to whole points, halves go up.",
    ROUND,
    {},
    lambda n: [_in("in", "points", "points"), _out("out", "points", "whole points")],
)
_def(
    "factorConst",
    "calc",
    "Factor: fixed",
    "Calculation",
    "A fixed multiplier, e.g. 1.1.",
    FACTOR,
    {"factorMilli": 1100},
    lambda n: [_out("factor", "factor", "factor")],
)
_def(
    "factorCount",
    "calc",
    "Factor: from a count",
    "Calculation",
    "The factor to the power of a count.",
    FACTOR,
    {"factorMilli": 1100},
    lambda n: [_in("count", "count", "count"), _out("factor", "factor", "factor")],
)
_def(
    "factorList",
    "calc",
    "Factor: from a list",
    "Calculation",
    "One factor for each list entry that counts (the rescue order).",
    FACTOR,
    {
        "factorMilli": 1400,
        "lessMilli": 0,
        "floorMilli": 0,
        "kindField": "kind",
        "zoneField": "zone",
        "rightZone": {"live": "green", "dead": "red"},
        "liveKind": "live",
        "deadKind": "dead",
        "deadAfterLive": False,
    },
    _factor_list_ports,
)
_def(
    "multiply",
    "calc",
    "Multiply score by",
    "Calculation",
    "Points times each factor wired in, in link order.",
    FACTOR,
    {},
    lambda n: [
        _in("points", "points", "points"),
        _in("factors", "factor", "factors", 1, None),
        _out("out", "points", "points"),
    ],
)

# The final score
_def(
    "final",
    "final",
    "Final score",
    "Final",
    "The number the run gets. Exactly one per graph.",
    "#2c1a10",
    {},
    lambda n: [
        _in("score", "points", "score"),
        _in("raw", "points", "raw score shown", 0, 1),
        _in("time", "time", "time (tie-break)", 0, 1),
    ],
)


def ports_of(node: dict) -> list[Port]:
    spec = NODE_TYPES.get(node.get("type"))
    return spec.ports(node) if spec else []


def port_of(node: dict, port_id) -> Port | None:
    return next((p for p in ports_of(node) if p.id == port_id), None)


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


def _reaches(graph: dict, start, goal) -> bool:
    seen, stack = set(), [start]
    while stack:
        current = stack.pop()
        if current == goal:
            return True
        if current in seen:
            continue
        seen.add(current)
        stack.extend(
            link["to"]["node"]
            for link in model.links_from(graph, current)
            if "node" in (link.get("to") or {})
        )
    return False


def can_connect(
    graph, from_node, from_port, to_node, to_port, *, ignore_link=None
) -> tuple[bool, str]:
    """May this output be wired to this input? ``from_node``/``to_node``/``ignore_link`` are ids."""
    a_node, b_node = model.node(graph, from_node), model.node(graph, to_node)
    a = port_of(a_node, from_port) if a_node else None
    b = port_of(b_node, to_port) if b_node else None
    if not a or not b:
        return False, "That port does not exist."
    if a.dir != "out" or b.dir != "in":
        return False, "Wire from an output (right) to an input (left)."
    if from_node == to_node:
        return False, "A node cannot feed itself."
    if a.type != b.type:
        return False, (
            f"{LINK_TYPES[a.type].label} cannot go into a {LINK_TYPES[b.type].label.lower()} input. "
            "Links connect only matching types."
        )
    others = [
        link for link in graph["links"] if link.get("id") != ignore_link or ignore_link is None
    ]
    if any(
        (link.get("from") or {}) == {"node": from_node, "port": from_port}
        and (link.get("to") or {}) == {"node": to_node, "port": to_port}
        for link in others
    ):
        return False, "Already wired."
    used = sum(1 for link in others if (link.get("to") or {}) == {"node": to_node, "port": to_port})
    if b.max is not None and used >= b.max:
        return False, f"“{b.label}” takes at most {b.max} link{'' if b.max == 1 else 's'}."
    if _reaches(graph, to_node, from_node):
        return False, "That would make a loop: a node cannot depend on its own result."
    return True, ""


def describe() -> dict:
    """JSON for the palette."""
    return {
        "types": {
            t.type: {
                "label": t.label,
                "kind": t.kind,
                "group": t.group,
                "blurb": t.blurb,
                "color": t.color,
                "defaults": t.defaults,
            }
            for t in NODE_TYPES.values()
        },
        "linkTypes": {k: {"label": v.label, "color": v.color} for k, v in LINK_TYPES.items()},
    }
