"""The graph check: every reason a rule graph cannot score, as plain-sentence problems.

``analyse`` is total: any JSON in, a list of problems out, never an exception.
"""

import copy
from contextlib import suppress
from dataclasses import dataclass, field
from fractions import Fraction
from typing import NamedTuple

from core.rule_graph import model
from core.rule_graph.catalogue import (
    COLUMN_IN,
    COMBINE_TYPES,
    LINK_TYPES,
    NODE_TYPES,
    REDUCERS,
    SCALAR_ONLY,
    label_of,
    ports_of,
    question_list,
    weighted_entries,
)
from core.rule_graph.fields import stored_problems
from core.rule_graph.units import decimal_text, parse_decimal, whole
from core.rule_graph.wiring import Wiring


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

    def as_json(self) -> dict:
        return {
            "level": self.level,
            "code": self.code,
            "message": self.message,
            "nodes": list(self.nodes),
            "links": list(self.links),
            "field": self.field,
        }


class Analysis(NamedTuple):
    problems: list[Problem]
    #: The nodes whose output is one value per row of a list (a column): the editor draws their
    #: links as Rows links.
    rows: list[str]


class Report(list):
    """The problems found so far; calling it adds one."""

    def __call__(self, code, message, nodes=(), *, links=(), field="", level="error") -> None:
        self.append(Problem(level, code, message, list(nodes), list(links), field))


def errors(problems: list[Problem]) -> list[Problem]:
    return [p for p in problems if p.level == "error" and p.blocking]


def _name(n: dict) -> str:
    return f"“{label_of(n)}”"


def check(graph: object) -> list[Problem]:
    return analyse(graph).problems


def analyse(graph: object) -> Analysis:
    """The problems of ``graph`` and its row nodes; one walk gives both."""
    report = Report()
    try:
        graph = model.read(graph)
    except model.GraphFormatError as exc:
        report("format", str(exc))
        return Analysis(report, [])
    scoring = graph.get("league") in model.SCORING_SCOPES
    known = _known_nodes(graph, report)
    finals = [i for i, n in known.items() if NODE_TYPES[n["type"]].kind == "final"]
    final_name = "Score" if scoring else "Final score"
    if len(finals) != 1:
        report(
            "final-count",
            f"There are {len(finals)} {final_name}s; there must be exactly one."
            if finals
            else f"There is no {final_name}; add exactly one.",
            finals,
        )
    # Each node's ports are computed once: a List node has one port per field.
    ports = {i: {p.id: p for p in ports_of(n)} for i, n in known.items()}
    wiring = Wiring(_sound_links(graph, known, ports, report))
    _check_port_counts(known, ports, wiring, report)
    if loop := wiring.loop(known):
        names = " → ".join(_name(known[i]) for i in loop)
        report("cycle", f"The graph loops back on itself through {names}.", loop)
    if finals:
        _check_reach(known, wiring.reach(finals, back=True), scoring, final_name, report)
    _check_settings(known, report)
    shape = _check_shapes(known, ports, wiring, report)
    _check_divisors(known, wiring, report)
    _check_weighted_wiring(known, wiring, report)
    _check_part_scores(known, wiring, report)
    if not scoring:
        _check_binds(graph, known, report)
    return Analysis(report, [i for i, s in shape.items() if s is not None])


def _known_nodes(graph, report) -> dict[str, dict]:
    """The nodes of a known type by id, the first of each id."""
    by_id: dict[str, dict] = {}
    for n in graph["nodes"]:
        if n["id"] in by_id:
            report("duplicate-id", f"Two nodes share the id {n['id']}.", [n["id"]])
            continue
        by_id[n["id"]] = n
        if n["type"] not in NODE_TYPES:
            report("unknown-type", f"{_name(n)} has an unknown type.", [n["id"]])
    known = {i: n for i, n in by_id.items() if n["type"] in NODE_TYPES}
    for i, n in known.items():
        if graph.get("league") not in NODE_TYPES[n["type"]].scopes:
            report(
                "wrong-scope",
                f"{_name(n)} cannot be used in this kind of graph; take it out.",
                [i],
            )
    return known


def _sound_links(graph, known, ports, report) -> list[dict]:
    """The links that run from an output to an input of nodes that are there."""
    sound = []
    for link in graph["links"]:
        start, end = link["from"], link["to"]
        if start["node"] not in known or end["node"] not in known:
            report("link-end", "A link ends at a node that is not there.", links=[link["id"]])
            continue
        a, b = known[start["node"]], known[end["node"]]
        ends, links = [a["id"], b["id"]], [link["id"]]
        pa, pb = ports[a["id"]].get(start["port"]), ports[b["id"]].get(end["port"])
        if b["type"] == "hand" and end["port"] == "else":
            report(
                "typed-in-input",
                f"{_name(b)} takes no link: a typed-in score is an input, nothing is wired into it."
                " Wire its score into an If to use another number when none is typed.",
                ends,
                links=links,
            )
        elif not pa or not pb:
            report(
                "port-missing",
                f"A link from {_name(a)} to {_name(b)} uses a port that no longer exists"
                " (a setting changed the ports).",
                ends,
                links=links,
            )
        elif pa.dir != "out" or pb.dir != "in":
            report(
                "direction",
                f"A link from {_name(a)} to {_name(b)} does not run from an output to an input.",
                ends,
                links=links,
            )
        else:
            if pa.type != pb.type:
                gives, needs = (LINK_TYPES[p.type].label.lower() for p in (pa, pb))
                report(
                    "type-mismatch",
                    f"{_name(a)} gives {gives} but “{pb.label}” of {_name(b)} needs {needs}.",
                    ends,
                    links=links,
                    field=f"port:{pb.id}",
                )
            sound.append(link)
    return sound


def _check_port_counts(known, ports, wiring, report):
    for node_id, n in known.items():
        for p in ports[node_id].values():
            if p.dir != "in":
                continue
            wired = wiring.into.get((node_id, p.id), [])
            if len(wired) < p.min:
                report(
                    "needs-input",
                    f"{_name(n)} needs {'a link' if p.min == 1 else f'{p.min} links'} into “{p.label}”.",
                    [node_id],
                    field=f"port:{p.id}",
                )
            if p.max is not None and len(wired) > p.max:
                report(
                    "too-many",
                    f"{_name(n)}: “{p.label}” takes at most {p.max} link{'' if p.max == 1 else 's'}"
                    f" but has {len(wired)}.",
                    [node_id],
                    links=[link["id"] for link in wired],
                    field=f"port:{p.id}",
                )


def _check_reach(known, feeds, scoring, final_name, report):
    """The nodes that lead nowhere; ``feeds`` are those that lead to the final node."""
    for node_id, n in known.items():
        if node_id in feeds:
            continue
        if NODE_TYPES[n["type"]].kind == "input":
            report(
                "unused-input",
                f"{_name(n)} is not used: nothing wired from it reaches the result."
                if scoring
                else f"{_name(n)} is on the judge screen but nothing scores it.",
                [node_id],
                level="note",
            )
        else:
            report(
                "dangling",
                f"{_name(n)} does not lead to the {final_name}; wire it in or remove it.",
                [node_id],
                level="note" if scoring else "error",  # a part added later arrives unwired
            )


def _check_settings(known, report):
    for node_id, n in known.items():
        if model.non_finite(n):
            report("setting", f"{_name(n)} holds a number that is not finite.", [node_id])
        for key, sentence in stored_problems(n):
            report("setting", f"{_name(n)}: the setting “{key}”: {sentence}", [node_id], field=key)


# How each number-making node passes on "may be a fraction": from which of its ports.
_FRAC_FROM = {
    "add": None, "subtract": None, "multiply": None, "min": None, "max": None, "sum": None,
    "product": None, "running_sum": None, "if": ("then", "else"), "power": ("base",),
}  # fmt: skip
_UNWIRED = ""  # the list of a Combine judges node with no scores yet: a column, of no known list


def _decimals(value) -> bool:
    try:
        return parse_decimal(value).denominator != 1
    except ValueError:
        return False


def _gives_fraction(n, sources, frac) -> bool:
    """Whether the node can give a fraction; ``frac``: the same of the nodes before it."""
    kind, settings = n["type"], n["settings"]
    if kind == "number":
        return _decimals(settings.get("value"))
    if kind in ("divide", "mean"):
        return True
    if kind == "round":
        return whole(settings.get("decimals")) not in (None, 0)
    if kind == "lookup":
        values = settings.get("values")
        return isinstance(values, list) and any(_decimals(v) for v in values)
    port_ids = _FRAC_FROM.get(kind, ())
    return any(frac[s] for p in (sources if port_ids is None else port_ids) for s in sources[p])


def _check_shapes(known, ports, wiring, report) -> dict:
    """Walk the wiring from the inputs: is each value one number or one per row (of which list), and may it
    be a fraction? Reports mixed lists, reducers fed one value, a column or a fraction at Final, and a
    fractional exponent. Nodes inside a loop are never reached (the loop is reported on its own).
    Returns the shape of each node reached."""
    shape: dict[str, object] = {}  # None: one value; else the id of the list the column belongs to
    frac: dict[str, bool] = {}
    for node_id in wiring.order(known):
        n = known[node_id]
        kind = n["type"]
        if kind in SCALAR_ONLY:
            _check_scalar_inputs(n, ports[node_id], wiring, shape, report)
        sources = {
            p.id: [link["from"]["node"] for link in wiring.into.get((node_id, p.id), ())]
            for p in ports[node_id].values()
            if p.dir == "in"
        }
        in_shapes = [shape[s] for port in sources.values() for s in port]
        columns = list(dict.fromkeys(x for x in in_shapes if x not in (None, _UNWIRED)))
        out_shape = columns[0] if columns else _UNWIRED if _UNWIRED in in_shapes else None
        if kind in COLUMN_IN and sources["in"] and out_shape is None:
            report(
                "needs-column",
                f"{_name(n)} needs a column of rows (from a List), but gets a single value.",
                [node_id],
                field="port:in",
            )
        if len(columns) > 1:
            lists = [c for c in columns if c in known]
            report(
                "column-mismatch",
                f"{_name(n)} mixes rows of {len(columns)} different lists; "
                "it can only combine values of one list."
                if known[lists[0]]["type"] == "list"
                else f"{_name(n)} combines values per question of different sets of questions; "
                "add a Sum to each of them first.",
                [node_id, *lists],
            )
        if kind in REDUCERS:
            out_shape = None
        elif kind == "list":
            out_shape = node_id
        elif kind in COMBINE_TYPES:
            wired = [link["from"] for link in wiring.into.get((node_id, "scores"), ())]
            out_shape = question_list(wired[0]["node"], wired[0]["port"]) if wired else _UNWIRED
        if kind == "power" and any(frac[s] for s in sources["exponent"]):
            report(
                "exponent-fraction",
                f"{_name(n)}: the exponent can be a fraction; use a whole number (or add a Round node).",
                [node_id],
                field="port:exponent",
            )
        if NODE_TYPES[kind].kind == "final":
            _check_final(n, sources, known, shape, frac, wiring, report)
        shape[node_id], frac[node_id] = out_shape, _gives_fraction(n, sources, frac)
    return shape


def _check_scalar_inputs(n, ports, wiring, shape, report):
    """These nodes take one number per team: a column of per-question values needs a Sum first."""
    for port in ports.values():
        for link in wiring.into.get((n["id"], port.id), ()):
            if shape[link["from"]["node"]] is not None:
                report(
                    "needs-scalar",
                    f"{_name(n)} gets one value per question at “{port.label}”; "
                    "add a Sum so it gets a single number.",
                    [n["id"], link["from"]["node"]],
                    links=[link["id"]],
                    field=f"port:{port.id}",
                )


def _check_final(n, sources, known, shape, frac, wiring, report):
    final_name = "Score" if n["type"] == "result" else "Final score"
    for port, ids in sources.items():
        links = [link["id"] for link in wiring.into.get((n["id"], port), ())]
        for src in ids:
            if shape[src] is not None:
                report(
                    "column-at-final",
                    f"{_name(known[src])} gives one value per row of a list; "
                    f"add a Sum or Count so the {final_name} gets a single number.",
                    [n["id"], src],
                    links=links,
                    field=f"port:{port}",
                )
            elif n["type"] == "final" and port in ("score", "raw") and frac[src]:
                report(
                    "fraction-at-final",
                    f"{_name(known[src])} can give a fraction of a point at the "
                    f"{'score' if port == 'score' else 'raw score'}; add a Round node before the Final score.",
                    [n["id"], src],
                    links=links,
                    field=f"port:{port}",
                )


def _check_divisors(known, wiring, report):
    for node_id, n in known.items():
        if n["type"] != "divide":
            continue
        for link in wiring.into.get((node_id, "b"), ()):
            src = known[link["from"]["node"]]
            zero = False
            if src["type"] == "number":
                with suppress(ValueError):  # a bad number is reported as a setting problem
                    zero = parse_decimal(src["settings"].get("value")) == 0
            if zero:
                report(
                    "divide-by-zero",
                    f"{_name(n)} divides by {_name(src)}, which is 0.",
                    [node_id, src["id"]],
                    links=[link["id"]],
                    field="port:b",
                )


def _check_part_scores(known, wiring, report):
    """A Score on its pages must follow exactly one document or interview (any nodes between)."""
    for node_id, n in known.items():
        if n["type"] != "part_score":
            continue
        before = wiring.reach([node_id], back=True)
        items = [i for i in known if i in before and known[i]["type"] == "assessed"]
        if len(items) != 1:
            report(
                "part-score-item",
                f"{_name(n)}: Score on its pages must follow exactly one document or interview.",
                [node_id, *items],
            )


def _check_weighted_wiring(known, wiring, report):
    """Notes on a Weighted node: an entry nothing feeds, and percent weights that do not add up to 100."""
    for node_id, n in known.items():
        if n["type"] != "weighted":
            continue
        wired = 0
        for e in weighted_entries(n):
            if not wiring.into.get((node_id, f"in.{e['key']}")):
                shown = e["label"] if isinstance(e.get("label"), str) and e["label"] else e["key"]
                report(
                    "entry-unwired",
                    f"{_name(n)}: “{shown}” has no link, so it counts 0.",
                    [node_id],
                    field=f"port:in.{e['key']}",
                    level="note",
                )
            else:
                with suppress(ValueError):  # a bad weight is reported as a setting problem
                    wired += parse_decimal(e.get("weight"))
        if n["settings"].get("mode") != "points" and wired and abs(wired - 100) > Fraction(1, 100):
            report(
                "weights-total",
                f"{_name(n)}: the weights of the wired entries add up to {decimal_text(wired)},"
                " not 100.",
                [node_id],
                field="entries",
                level="note",
            )


def _check_binds(graph, known, report):
    inputs = {i: n for i, n in known.items() if NODE_TYPES[n["type"]].kind == "input"}
    # normalize_binds edits in place: run it on a copy and report what it cleared.
    probe = copy.deepcopy({"league": graph.get("league"), "nodes": list(known.values())})
    before = {n["id"]: n.get("binds") for n in probe["nodes"]}
    notes = model.normalize_binds(probe)
    cleared = [n["id"] for n in probe["nodes"] if before[n["id"]] and not n.get("binds")]
    for node_id, note in zip(cleared, notes, strict=False):
        report("bind-cleared", note, [node_id], level="note")
    for node_id, n in inputs.items():
        if not n.get("binds") and node_id not in cleared:
            report(
                "no-binds",
                f"{_name(n)} is not linked to a field of the judge screen, so it always scores its default.",
                [node_id],
                level="note",
            )
