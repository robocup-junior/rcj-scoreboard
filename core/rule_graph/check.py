"""The graph check: every reason a rule graph cannot score, as plain-sentence problems.

``check`` is total: any JSON in, a list of problems out, never an exception. Ported from the
spike's graph-engine.js with the extra codes the plan lists.
"""

import copy
from contextlib import suppress
from dataclasses import dataclass, field
from fractions import Fraction

from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from core.rule_graph import model
from core.rule_graph.catalogue import (
    COMBINE_TYPES,
    LINK_TYPES,
    NODE_TYPES,
    ports_of,
    weighted_entries,
)
from core.rule_graph.check_settings import check_setting_types, check_settings, node_name
from core.rule_graph.port_kinds import (
    COLUMN_IN as _COLUMN_IN,
)
from core.rule_graph.port_kinds import (
    SCALAR_ONLY as _SCALAR_ONLY,
)
from core.rule_graph.port_kinds import (
    port_kinds,
)
from core.rule_graph.units import (
    decimal_text,
    parse_decimal,
    whole,
)


@dataclass
class Problem:
    level: str  # "error" | "note"
    code: str
    message: str
    nodes: list = field(default_factory=list)
    links: list = field(default_factory=list)
    field: str = ""  # pop-up field key ("port:score", "table", "value"), or ""
    #: An error that is shown (red, on the node) but does not stop a Save or a preview: the graph
    #: still works, the page only tells what is wrong with it.
    blocking: bool = True
    #: A dry-run problem's own sentence, without "The rules cannot be scored"; else "".
    reason: str = ""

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
    return [p for p in problems if p.level == "error" and p.blocking]


def _type_label(type_id) -> str:
    link_type = LINK_TYPES.get(type_id) if isinstance(type_id, str) else None
    return str(link_type.word if link_type else type_id)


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
    return analyse(graph)[0]


def analyse(graph: object) -> tuple[list[Problem], list[str]]:
    """The problems of ``graph`` and its row nodes: the nodes whose output is one value per row of a list
    (a column), which the editor draws as Rows links. One walk gives both."""
    found, shape = _analyse(graph)
    return found, [i for i, s in shape.items() if s is not None]


__all__ = ["Problem", "analyse", "check", "errors", "port_kinds"]  # not translated


def _analyse(graph: object) -> tuple[list[Problem], dict]:
    """The problems of ``graph`` and the shape of each node (see ``_check_shapes``)."""
    try:
        graph = model.read(graph)
    except model.GraphFormatError as exc:
        return [Problem("error", "format", str(exc))], {}
    out: list[Problem] = []
    scoring = graph.get("league") in model.SCORING_SCOPES

    def problem(level, code, message, nodes=(), links=(), field=""):
        out.append(Problem(level, code, message, list(nodes), list(links), field))

    # Nodes: one index of the usable ones.
    by_id: dict[str, dict] = {}
    for n in graph["nodes"]:
        node_id = n.get("id")
        if not isinstance(node_id, str) or not node_id:
            problem("error", "format", _("A node has no id."))
            continue
        if node_id in by_id:
            problem(
                "error",
                "duplicate-id",
                _("Two nodes share the id %(id)s.") % {"id": node_id},
                [node_id],
            )
            continue
        by_id[node_id] = n
        if not isinstance(n.get("type"), str) or n["type"] not in NODE_TYPES:
            problem(
                "error",
                "unknown-type",
                _("“%(name)s” has an unknown type.") % {"name": node_name(n)},
                [node_id],
            )
    known = {i: _view(n) for i, n in by_id.items() if n.get("type") in NODE_TYPES}
    finals = [i for i, n in known.items() if NODE_TYPES[n["type"]].kind == "final"]
    league = graph.get("league")
    for i, n in known.items():
        if league not in NODE_TYPES[n["type"]].scopes:
            problem(
                "error",
                "wrong-scope",
                _("“%(name)s” cannot be used in this kind of graph; take it out.")
                % {"name": node_name(n)},
                [i],
            )
    if len(finals) != 1:
        if scoring:
            message = (
                _("There are %(count)s Scores; there must be exactly one.")
                if finals
                else _("There is no Score; add exactly one.")
            )
        else:
            message = (
                _("There are %(count)s Final scores; there must be exactly one.")
                if finals
                else _("There is no Final score; add exactly one.")
            )
        problem("error", "final-count", message % {"count": len(finals)}, finals)

    # Links. Each node's ports are computed once (a List node has one port per field).
    port_map = {i: {p.id: p for p in ports_of(n)} for i, n in known.items()}
    ok_links: list[dict] = []
    for link in graph["links"]:
        link_id = link.get("id")
        ends = (link.get("from"), link.get("to"))
        if not all(_str_end(e) for e in ends) or not all(e["node"] in known for e in ends):
            problem(
                "error", "link-end", _("A link ends at a node that is not there."), [], [link_id]
            )
            continue
        a, b = known[ends[0]["node"]], known[ends[1]["node"]]
        names = {"first": node_name(a), "second": node_name(b)}
        ports = (
            port_map[a["id"]].get(ends[0]["port"]),
            port_map[b["id"]].get(ends[1]["port"]),
        )
        if b["type"] == "hand" and ends[1]["port"] == "else":
            problem(
                "error",
                "typed-in-input",
                _(
                    "“%(name)s” takes no link: a typed-in score is an input, nothing is wired into it."
                    " Wire its score into an If to use another number when none is typed."
                )
                % {"name": node_name(b)},
                [a["id"], b["id"]],
                [link_id],
            )
            continue
        if not all(ports):
            problem(
                "error",
                "port-missing",
                _(
                    "A link from “%(first)s” to “%(second)s” uses a port that no longer exists"
                    " (a setting changed the ports)."
                )
                % names,
                [a["id"], b["id"]],
                [link_id],
            )
            continue
        pa, pb = ports
        if pa.dir != "out" or pb.dir != "in":
            problem(
                "error",
                "direction",
                _(
                    "A link from “%(first)s” to “%(second)s” does not run from an output to an input."
                )
                % names,
                [a["id"], b["id"]],
                [link_id],
            )
            continue
        if pa.type != pb.type:
            problem(
                "error",
                "type-mismatch",
                _("“%(first)s” gives %(given)s but “%(port)s” of “%(second)s” needs %(wanted)s.")
                % {
                    **names,
                    "given": _type_label(pa.type),
                    "port": pb.label,
                    "wanted": _type_label(pb.type),
                },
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
        for p in port_map[node_id].values():
            if p.dir != "in":
                continue
            wired = into.get((node_id, p.id), [])
            if len(wired) < p.min:
                problem(
                    "error",
                    "needs-input",
                    (
                        _("“%(name)s” needs a link into “%(port)s”.")
                        if p.min == 1
                        else _("“%(name)s” needs %(count)s links into “%(port)s”.")
                    )
                    % {"name": node_name(n), "count": p.min, "port": p.label},
                    [node_id],
                    [],
                    f"port:{p.id}",
                )
            if p.max is not None and len(wired) > p.max:
                problem(
                    "error",
                    "too-many",
                    ngettext(
                        "“%(name)s”: “%(port)s” takes at most %(count)s link but has %(wired)s.",
                        "“%(name)s”: “%(port)s” takes at most %(count)s links but has %(wired)s.",
                        p.max,
                    )
                    % {
                        "name": node_name(n),
                        "port": p.label,
                        "count": p.max,
                        "wired": len(wired),
                    },
                    [node_id],
                    [link.get("id") for link in wired],
                    f"port:{p.id}",
                )

    cycle = _find_cycle(known, outgoing)
    if cycle:
        problem(
            "error",
            "cycle",
            _("The graph loops back on itself through %(nodes)s.")
            % {"nodes": " → ".join(f"“{node_name(known[i])}”" for i in cycle)},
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
                    (
                        _("“%(name)s” is not used: nothing wired from it reaches the result.")
                        if scoring
                        else _("“%(name)s” is on the judge screen but nothing scores it.")
                    )
                    % {"name": node_name(n)},
                    [node_id],
                )
            else:
                problem(
                    "note" if scoring else "error",  # a part added later arrives unwired
                    "dangling",
                    (
                        _("“%(name)s” does not lead to the Score; wire it in or remove it.")
                        if scoring
                        else _(
                            "“%(name)s” does not lead to the Final score; wire it in or remove it."
                        )
                    )
                    % {"name": node_name(n)},
                    [node_id],
                )

    check_setting_types(known, problem)
    check_settings(known, problem)
    shape = _check_shapes(known, port_map, finals, into, feeders, outgoing, problem)
    _check_divisors(known, into, problem)
    _check_weighted_wiring(known, into, problem)
    _check_part_scores(known, feeders, problem)
    if not scoring:
        _check_binds(graph, known, problem)
    return out, shape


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


# How each number-making node passes on "may be a fraction": from which of its ports.
_FRAC_FROM = {
    "add": None, "subtract": None, "multiply": None, "min": None, "max": None, "sum": None,
    "product": None, "running_sum": None, "if": ("then", "else"), "power": ("base",),
}  # fmt: skip


def _decimals(value) -> bool:
    try:
        return parse_decimal(value).denominator != 1
    except ValueError:
        return False


def _check_shapes(known, port_map, finals, into, feeders, outgoing, problem):
    """Walk the wiring from the inputs: is each value one number or one per row (of which list), and may it
    be a fraction? Reports mixed lists, reducers fed one value, a column or a fraction at Final, and a
    fractional exponent. Nodes inside a loop are never reached (the cycle is reported on its own).
    Returns the shape of each node reached."""
    waiting = {i: len(feeders.get(i, ())) for i in known}
    order = [i for i, d in waiting.items() if d == 0]
    shape: dict[str, object] = {}  # None: one value; else the id of the list the column belongs to
    frac: dict[str, bool] = {}
    for node_id in order:  # grows while we go
        n = known[node_id]
        kind = n["type"]
        if kind in _SCALAR_ONLY:
            _check_scalar_inputs(n, port_map[node_id], into, shape, problem)
        sources = {
            p.id: [link["from"]["node"] for link in into.get((node_id, p.id), [])]
            for p in port_map[node_id].values()
            if p.dir == "in"
        }
        in_shapes = [shape[s] for port in sources.values() for s in port if s in shape]
        columns = list(dict.fromkeys(x for x in in_shapes if x is not None))
        out_shape = columns[0] if columns else None
        if kind in _COLUMN_IN:
            if sources.get("in") and not columns:
                problem(
                    "error",
                    "needs-column",
                    _("“%(name)s” needs a column of rows (from a List), but gets a single value.")
                    % {"name": node_name(n)},
                    [node_id],
                    [],
                    "port:in",
                )
            if kind in ("sum", "product", "count_yes"):
                out_shape = None
        if len(columns) > 1:
            problem(
                "error",
                "column-mismatch",
                _(
                    "“%(name)s” mixes rows of %(count)s different lists; it can only combine values"
                    " of one list."
                )
                % {"name": node_name(n), "count": len(columns)},
                [node_id, *columns],
            )
        if kind == "list":
            out_shape = node_id
        elif kind in COMBINE_TYPES:
            out_shape = "questions"
        port_ids = _FRAC_FROM.get(kind, ())
        ports = list(sources) if port_ids is None else port_ids
        if kind == "number":
            out_frac = _decimals(n["settings"].get("value"))
        elif kind in ("divide", "mean"):
            out_frac = True
        elif kind == "round":
            out_frac = whole(n["settings"].get("decimals")) not in (None, 0)
        elif kind == "lookup":
            values = n["settings"].get("values")
            out_frac = isinstance(values, list) and any(_decimals(v) for v in values)
        else:
            out_frac = any(frac.get(s) for p in ports for s in sources.get(p, ()))
        if kind == "power" and any(frac.get(s) for s in sources.get("exponent", ())):
            problem(
                "error",
                "exponent-fraction",
                _(
                    "“%(name)s”: the exponent can be a fraction; use a whole number (or add a Round"
                    " node)."
                )
                % {"name": node_name(n)},
                [node_id],
                [],
                "port:exponent",
            )
        if NODE_TYPES[kind].kind == "final":
            _check_final(n, sources, known, shape, frac, into, problem)
        shape[node_id], frac[node_id] = out_shape, out_frac
        for target in outgoing.get(node_id, ()):
            waiting[target] -= 1
            if waiting[target] == 0:
                order.append(target)
    return shape


def _check_scalar_inputs(n, ports, into, shape, problem):
    """These nodes take one number per team: a column of per-question values needs a Sum first."""
    for port in ports.values():
        for link in into.get((n["id"], port.id), []) if port.dir == "in" else []:
            if shape.get(link["from"]["node"]) is not None:
                problem(
                    "error",
                    "needs-scalar",
                    _(
                        "“%(name)s” gets one value per question at “%(port)s”; add a Sum so it gets"
                        " a single number."
                    )
                    % {"name": node_name(n), "port": port.label},
                    [n["id"], link["from"]["node"]],
                    [link.get("id")],
                    f"port:{port.id}",
                )


def _check_final(n, sources, known, shape, frac, into, problem):
    for port, ids in sources.items():
        links = [link.get("id") for link in into.get((n["id"], port), [])]
        for src in ids:
            if shape.get(src) is not None:
                problem(
                    "error",
                    "column-at-final",
                    (
                        _(
                            "“%(name)s” gives one value per row of a list; add a Sum or Count so the"
                            " Score gets a single number."
                        )
                        if n["type"] == "result"
                        else _(
                            "“%(name)s” gives one value per row of a list; add a Sum or Count so the"
                            " Final score gets a single number."
                        )
                    )
                    % {"name": node_name(known[src])},
                    [n["id"], src],
                    links,
                    f"port:{port}",
                )
            elif n["type"] == "final" and port in ("score", "raw") and frac.get(src):
                problem(
                    "error",
                    "fraction-at-final",
                    (
                        _(
                            "“%(name)s” can give a fraction of a point at the score; add a Round node"
                            " before the Final score."
                        )
                        if port == "score"
                        else _(
                            "“%(name)s” can give a fraction of a point at the raw score; add a Round"
                            " node before the Final score."
                        )
                    )
                    % {"name": node_name(known[src])},
                    [n["id"], src],
                    links,
                    f"port:{port}",
                )


def _check_divisors(known, into, problem):
    for node_id, n in known.items():
        if n["type"] != "divide":
            continue
        for link in into.get((node_id, "b"), []):
            src = known[link["from"]["node"]]
            if src["type"] == "number":
                try:
                    zero = parse_decimal(src["settings"].get("value")) == 0
                except ValueError:
                    zero = False
                if zero:
                    problem(
                        "error",
                        "divide-by-zero",
                        _("“%(name)s” divides by “%(divisor)s”, which is 0.")
                        % {"name": node_name(n), "divisor": node_name(src)},
                        [node_id, src["id"]],
                        [link.get("id")],
                        "port:b",
                    )


def _check_part_scores(known, feeders, problem):
    """A Score on its pages must follow exactly one document or interview (any nodes between)."""
    for node_id, n in known.items():
        if n["type"] != "part_score":
            continue
        seen, stack, items = {node_id}, [node_id], []
        while stack:
            for source in feeders.get(stack.pop(), ()):
                if source in seen:
                    continue
                seen.add(source)
                if known[source]["type"] == "assessed":
                    items.append(source)
                stack.append(source)
        if len(items) != 1:
            problem(
                "error",
                "part-score-item",
                _("“%(name)s”: Score on its pages must follow exactly one document or interview.")
                % {"name": node_name(n)},
                [node_id, *items],
            )


def _check_weighted_wiring(known, into, problem):
    """Notes on a Weighted node: an entry nothing feeds, and percent weights that do not add up to 100."""
    for node_id, n in known.items():
        if n["type"] != "weighted":
            continue
        wired = 0
        for e in weighted_entries(n):
            if not into.get((node_id, f"in.{e['key']}")):
                shown = e["label"] if isinstance(e.get("label"), str) and e["label"] else e["key"]
                problem(
                    "note",
                    "entry-unwired",
                    _("“%(name)s”: “%(entry)s” has no link, so it counts 0.")
                    % {"name": node_name(n), "entry": shown},
                    [node_id],
                    [],
                    f"port:in.{e['key']}",
                )
            else:
                with suppress(ValueError):  # a bad weight is reported as a setting problem
                    wired += parse_decimal(e.get("weight"))
        if n["settings"].get("mode") != "points" and wired and abs(wired - 100) > Fraction(1, 100):
            problem(
                "note",
                "weights-total",
                _("“%(name)s”: the weights of the wired entries add up to %(total)s, not 100.")
                % {"name": node_name(n), "total": decimal_text(wired)},
                [node_id],
                [],
                "entries",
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
                _(
                    "“%(name)s” is not linked to a field of the judge screen, so it always scores its"
                    " default."
                )
                % {"name": node_name(n)},
                [node_id],
            )
