"""The graph check: every reason a rule graph cannot score, as plain-sentence problems.

``check`` is total: any JSON in, a list of problems out, never an exception. Ported from the
spike's graph-engine.js with the extra codes the plan lists.
"""

import copy
from dataclasses import dataclass, field

from rescue.rules.graph import model
from rescue.rules.graph.catalogue import LINK_TYPES, NODE_TYPES, ports_of


@dataclass
class Problem:
    level: str  # "error" | "note"
    code: str
    message: str
    nodes: list = field(default_factory=list)
    links: list = field(default_factory=list)
    field: str = ""  # pop-up field key ("port:score", "table", "value"), or ""

    def as_json(self) -> dict:
        return {
            "level": self.level,
            "code": self.code,
            "message": self.message,
            "nodes": list(self.nodes),
            "links": list(self.links),
            "field": self.field,
        }


def errors(problems: list[Problem]) -> list[Problem]:
    return [p for p in problems if p.level == "error"]


def _type_label(type_id) -> str:
    link_type = LINK_TYPES.get(type_id) if isinstance(type_id, str) else None
    return link_type.label.lower() if link_type else str(type_id)


def _is_number(value) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and value == value


def _name(n: dict) -> str:
    spec = NODE_TYPES.get(n.get("type")) if isinstance(n.get("type"), str) else None
    return f"“{n.get('label') or (spec.label if spec else n.get('type'))}”"


def _view(n: dict) -> dict:
    """The node with a dict ``settings`` so the catalogue's port functions cannot trip."""
    return n if isinstance(n.get("settings"), dict) else {**n, "settings": {}}


def _str_end(end) -> bool:
    return (
        isinstance(end, dict)
        and isinstance(end.get("node"), str)
        and isinstance(end.get("port"), str)
    )


def check(graph: object) -> list[Problem]:
    try:
        graph = model.read(graph)
    except model.GraphFormatError as exc:
        return [Problem("error", "format", str(exc))]
    out: list[Problem] = []

    def problem(level, code, message, nodes=(), links=(), field=""):
        out.append(Problem(level, code, message, list(nodes), list(links), field))

    # Nodes: one index of the usable ones.
    by_id: dict[str, dict] = {}
    for n in graph["nodes"]:
        node_id = n.get("id")
        if not isinstance(node_id, str) or not node_id:
            problem("error", "format", "A node has no id.")
            continue
        if node_id in by_id:
            problem("error", "duplicate-id", f"Two nodes share the id {node_id}.", [node_id])
            continue
        by_id[node_id] = n
        if not isinstance(n.get("type"), str) or n["type"] not in NODE_TYPES:
            problem("error", "unknown-type", f"{_name(n)} has an unknown type.", [node_id])
    known = {i: _view(n) for i, n in by_id.items() if n.get("type") in NODE_TYPES}
    finals = [i for i, n in known.items() if n["type"] == "final"]
    if len(finals) != 1:
        problem(
            "error",
            "final-count",
            f"There are {len(finals)} Final scores; there must be exactly one."
            if finals
            else "There is no Final score; add exactly one.",
            finals,
        )

    # Links.
    ok_links: list[dict] = []
    for link in graph["links"]:
        link_id = link.get("id")
        ends = (link.get("from"), link.get("to"))
        if not all(_str_end(e) for e in ends) or not all(e["node"] in known for e in ends):
            problem("error", "link-end", "A link ends at a node that is not there.", [], [link_id])
            continue
        a, b = known[ends[0]["node"]], known[ends[1]["node"]]
        ports = (
            {p.id: p for p in ports_of(a)}.get(ends[0]["port"]),
            {p.id: p for p in ports_of(b)}.get(ends[1]["port"]),
        )
        if not all(ports):
            problem(
                "error",
                "port-missing",
                f"A link from {_name(a)} to {_name(b)} uses a port that no longer exists"
                " (a setting changed the ports).",
                [a["id"], b["id"]],
                [link_id],
            )
            continue
        pa, pb = ports
        if pa.dir != "out" or pb.dir != "in":
            problem(
                "error",
                "direction",
                f"A link from {_name(a)} to {_name(b)} does not run from an output to an input.",
                [a["id"], b["id"]],
                [link_id],
            )
            continue
        if pa.type != pb.type:
            problem(
                "error",
                "type-mismatch",
                f"{_name(a)} gives {_type_label(pa.type)} but “{pb.label}” of {_name(b)}"
                f" needs {_type_label(pb.type)}.",
                [a["id"], b["id"]],
                [link_id],
                f"port:{pb.id}",
            )
        ok_links.append(link)

    into: dict[tuple[str, str], list[dict]] = {}
    feeders: dict[str, list[str]] = {}
    outgoing: dict[str, list[str]] = {}
    for link in ok_links:
        a, b = link["from"], link["to"]
        into.setdefault((b["node"], b["port"]), []).append(link)
        feeders.setdefault(b["node"], []).append(a["node"])
        outgoing.setdefault(a["node"], []).append(b["node"])

    for node_id, n in known.items():
        for p in ports_of(n):
            if p.dir != "in":
                continue
            wired = into.get((node_id, p.id), [])
            if len(wired) < p.min:
                problem(
                    "error",
                    "needs-input",
                    f"{_name(n)} needs {'a link' if p.min == 1 else f'{p.min} links'} into “{p.label}”.",
                    [node_id],
                    [],
                    f"port:{p.id}",
                )
            if p.max is not None and len(wired) > p.max:
                problem(
                    "error",
                    "too-many",
                    f"{_name(n)}: “{p.label}” takes at most {p.max} link{'' if p.max == 1 else 's'}"
                    f" but has {len(wired)}.",
                    [node_id],
                    [link.get("id") for link in wired],
                    f"port:{p.id}",
                )

    cycle = _find_cycle(known, outgoing)
    if cycle:
        problem(
            "error",
            "cycle",
            "The graph loops back on itself through "
            + " → ".join(_name(known[i]) for i in cycle)
            + ".",
            cycle,
        )

    # Dangling: reverse reachability from Final.
    feeds = set(finals)
    stack = list(finals)
    while stack:
        for src in feeders.get(stack.pop(), ()):
            if src not in feeds:
                feeds.add(src)
                stack.append(src)
    if finals:
        for node_id, n in known.items():
            if node_id in feeds:
                continue
            if NODE_TYPES[n["type"]].kind == "input":
                problem(
                    "note",
                    "unused-input",
                    f"{_name(n)} is on the judge screen but nothing scores it.",
                    [node_id],
                )
            else:
                problem(
                    "error",
                    "dangling",
                    f"{_name(n)} does not lead to the Final score; wire it in or remove it.",
                    [node_id],
                )

    _check_list_fields(known, into, problem)
    _check_setting_types(known, problem)
    _check_settings(known, problem)
    _check_rounding(known, finals, into, problem)
    _check_binds(graph, known, problem)
    return out


def _find_cycle(known: dict, outgoing: dict) -> list[str]:
    """One cycle as a list of node ids, or []. Iterative: graphs can be thousands deep."""
    state: dict[str, int] = {}  # 1 on the path, 2 done
    for root in known:
        if root in state:
            continue
        path = [root]
        iters = [iter(outgoing.get(root, ()))]
        state[root] = 1
        while path:
            for nxt in iters[-1]:
                if state.get(nxt) == 1:
                    return [*path[path.index(nxt) :], nxt]
                if nxt not in state:
                    state[nxt] = 1
                    path.append(nxt)
                    iters.append(iter(outgoing.get(nxt, ())))
                    break
            else:
                state[path.pop()] = 2
                iters.pop()
    return []


def _upstream_list(known, into, node_id, port):
    links = into.get((node_id, port))
    src = known.get(links[0]["from"]["node"]) if links else None
    return src if src and src["type"] == "list" else None


def _check_list_fields(known, into, problem):
    for node_id, n in known.items():
        if n["type"] not in ("table", "rowCount", "factorList"):
            continue
        source = _upstream_list(
            known, into, node_id, "entries" if n["type"] == "factorList" else "rows"
        )
        if not source:
            continue
        raw_fields = source["settings"].get("fields")
        fields = (
            {f.get("key"): f for f in raw_fields if isinstance(f, dict)}
            if isinstance(raw_fields, list)
            else {}
        )
        s = n["settings"]
        need = []
        if n["type"] == "table":
            lookup = s.get("lookup")
            if s.get("rowsWhere"):
                need.append((s["rowsWhere"], ["tick"], "only rows where", "rowsWhere"))
            if lookup == "category":
                by = s.get("by") if isinstance(s.get("by"), list) else []
                need += [(k, ["choice"], "category", f"by{i}") for i, k in enumerate(by)]
            elif lookup == "attempt":
                need.append((s.get("field"), ["count", "capped"], "attempt", "field"))
            elif lookup == "quantity":
                need.append((s.get("field"), ["count", "capped"], "quantity", "field"))
                if s.get("capField"):
                    need.append((s["capField"], ["number", "count"], "cap", "capField"))
            elif lookup == "perTile":
                need.append((s.get("tilesField"), ["number", "count"], "tiles", "tilesField"))
                need.append(
                    (s.get("attemptsField"), ["count", "capped"], "attempts", "attemptsField")
                )
        elif n["type"] == "rowCount":
            mode = s.get("mode")
            kinds = (
                ["count", "capped", "number"]
                if mode == "sum"
                else ["count", "capped"]
                if mode == "first"
                else ["tick"]
            )
            need.append((s.get("field"), kinds, "field", "field"))
        else:
            need.append((s.get("kindField"), ["choice"], "kind", "kindField"))
            need.append((s.get("zoneField"), ["choice"], "zone", "zoneField"))
        for key, kinds, what, setting in need:
            f = fields.get(key) if isinstance(key, str) else None
            if f is None:
                message = (
                    f"{_name(n)} uses “{key}” for “{what}”, but {_name(source)} has no field with that"
                    " name (it was removed or renamed)."
                    if key
                    else f"{_name(n)}: choose the field for “{what}”."
                )
                problem("error", "field-missing", message, [node_id, source["id"]], [], setting)
            elif f.get("kind") not in kinds:
                problem(
                    "error",
                    "field-kind",
                    f"{_name(n)}: “{what}” needs a {kinds[0]} field, but “{f.get('label') or key}”"
                    f" is a {f.get('kind')} field.",
                    [node_id, source["id"]],
                    [],
                    setting,
                )


_CARRY = ("points", "count", "factor")
_TEXT, _NUM, _NUM_OR_NONE = "text", "number", "number or none"
# Per node type: the settings a pop-up writes and the kind each must have when it is stored (a
# missing one is fine: the engine has a default). A tuple lists the only values an option takes.
_SETTING_TYPES: dict[str, dict] = {
    "ticks": {"countAs": ("one", "number")},
    "count": {"min": _NUM_OR_NONE, "max": _NUM_OR_NONE},
    "time": {"limit": _NUM_OR_NONE},
    "list": {"fields": "list"},
    "fixed": {"points": _NUM},
    "pointsPer": {"points": _NUM},
    "deduction": {"pointsOff": _NUM},
    "bonus": {"constant": _NUM},
    "sum": {"carries": _CARRY[:2]},
    "rowCount": {"mode": ("ticked", "first", "sum"), "field": _TEXT},
    "table": {
        "lookup": ("category", "attempt", "quantity", "perTile"),
        "rowsWhere": _TEXT,
        "by": "list of text",
        "table": "table",
        "field": _TEXT,
        "capField": _TEXT,
        "tilesField": _TEXT,
        "attemptsField": _TEXT,
        "totalCap": _NUM_OR_NONE,
    },
    "compare": {"carries": _CARRY[:2], "op": ("gt", "gte", "lt"), "limit": _NUM},
    "condition": {"carries": _CARRY, "mode": ("all", "any"), "otherwise": _NUM_OR_NONE},
    "floor": {"value": _NUM},
    "ceiling": {"value": _NUM},
    "factorConst": {"factorMilli": _NUM},
    "factorCount": {"factorMilli": _NUM},
    "factorList": {
        "factorMilli": _NUM,
        "lessMilli": _NUM,
        "floorMilli": _NUM,
        "kindField": _TEXT,
        "zoneField": _TEXT,
        "liveKind": _TEXT,
        "deadKind": _TEXT,
        "rightZone": "text by text",
    },
}


def _fits(value, kind) -> bool:
    if isinstance(kind, tuple):
        return isinstance(value, str) and value in kind
    if kind == _NUM:
        return _is_number(value)
    if kind == _NUM_OR_NONE:
        return value is None or _is_number(value)
    if kind == _TEXT:
        return value is None or isinstance(value, str)
    if kind == "list":
        return isinstance(value, list)
    if kind == "list of text":
        return isinstance(value, list) and all(isinstance(v, str) for v in value)
    if kind == "table":
        return value is None or isinstance(value, dict | list)
    return value is None or isinstance(value, dict)  # "text by text"


def _check_setting_types(known, problem):
    """A setting of the wrong kind (a forged save: an option that is a list, text for a number)."""
    for node_id, n in known.items():
        for key, kind in _SETTING_TYPES.get(n["type"], {}).items():
            if key in n["settings"] and not _fits(n["settings"][key], kind):
                problem(
                    "error",
                    "setting-type",
                    f"{_name(n)}: the setting “{key}” is not a valid value"
                    f" (it must be {'one of ' + ', '.join(kind) if isinstance(kind, tuple) else kind}).",
                    [node_id],
                    [],
                    key,
                )


def _check_settings(known, problem):
    for node_id, n in known.items():
        s = n["settings"]
        if n["type"] == "table":
            table = s.get("table")
            lookup = s.get("lookup")
            as_list = lookup in ("attempt", "perTile")
            if lookup in ("attempt", "perTile", "category", "quantity") and not (
                isinstance(table, list if as_list else dict) and table
            ):
                problem(
                    "error",
                    "table-empty",
                    f"{_name(n)} needs at least one row in its "
                    f"{'list of points' if as_list else 'table'}.",
                    [node_id],
                    [],
                    "table",
                )
        elif n["type"] in ("floor", "ceiling") and not _is_number(s.get("value")):
            problem("error", "no-value", f"{_name(n)} needs a number.", [node_id], [], "value")
        elif n["type"] == "capped" and not (_is_number(s.get("max")) and s["max"] >= 1):
            problem(
                "error",
                "capped-max",
                f"{_name(n)} needs a highest value of at least 1.",
                [node_id],
                [],
                "max",
            )


def _check_rounding(known, finals, into, problem):
    """A multiply upstream of Final with no rounding node between leaves a fraction."""
    for final_id in finals:
        for port in ("score", "raw"):
            start = [link["from"]["node"] for link in into.get((final_id, port), [])]
            seen, stack, found = set(start), list(start), []
            while stack:
                node_id = stack.pop()
                kind = known[node_id]["type"]
                if kind == "rounding":
                    continue
                if kind == "multiply":
                    found.append(node_id)
                    continue
                for link_port in ports_of(known[node_id]):
                    for link in (
                        into.get((node_id, link_port.id), []) if link_port.dir == "in" else []
                    ):
                        src = link["from"]["node"]
                        if src not in seen:
                            seen.add(src)
                            stack.append(src)
            if found:
                problem(
                    "error",
                    "fraction-at-final",
                    f"{_name(known[found[0]])} can leave a fraction of a point at the "
                    f"{'score' if port == 'score' else 'raw score'}; add a rounding node before the Final score.",
                    [final_id, *found],
                    [link.get("id") for link in into.get((final_id, port), [])],
                    f"port:{port}",
                )


def _check_binds(graph, known, problem):
    inputs = {i: n for i, n in known.items() if NODE_TYPES[n["type"]].kind == "input"}
    # normalize_binds edits in place: run it on a copy and report what it cleared.
    probe = copy.deepcopy({"league": graph.get("league"), "nodes": list(known.values())})
    before = {n["id"]: n.get("binds") for n in probe["nodes"]}
    notes = model.normalize_binds(probe)
    cleared = [n["id"] for n in probe["nodes"] if before[n["id"]] and not n.get("binds")]
    for node_id, note in zip(cleared, notes, strict=False):
        problem("note", "bind-cleared", note, [node_id])
    for node_id, n in inputs.items():
        if not n.get("binds") and node_id not in cleared:
            problem(
                "note",
                "no-binds",
                f"{_name(n)} is not linked to a field of the judge screen, so it always scores its default.",
                [node_id],
            )
