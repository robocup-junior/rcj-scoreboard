"""The exact graph evaluator: Kahn order over the links, elementwise nodes lifted over columns."""

from collections import deque
from dataclasses import dataclass, field
from fractions import Fraction
from functools import partial

from core.rule_graph import catalogue, model
from core.rule_graph.nodes import (
    ELEMENTWISE,
    NODE_FUNCS,
    STRICT,
    Column,
    RuleError,
    TooLarge,
    best_of,
    check_size,
    list_columns,
)


@dataclass
class Result:
    score: int
    raw_score: int
    time_seconds: int | None
    breakdown: list[dict] = field(default_factory=list)


class NodeError(Exception):
    """A node could not be evaluated; ``node_id`` names it."""

    def __init__(self, node_id, message: str):
        super().__init__(message)
        self.node_id = node_id


def to_json(value):
    """``Fraction`` -> int when whole, else ``{"n", "d"}``; ints and bools stay."""
    if isinstance(value, Fraction):
        return (
            value.numerator
            if value.denominator == 1
            else {"n": value.numerator, "d": value.denominator}
        )
    return value


def from_json(value):
    if isinstance(value, dict):
        return Fraction(value["n"], value["d"])
    return value


def _end(link: dict, side: str) -> dict:
    end = link.get(side)
    return end if isinstance(end, dict) else {}


def _order(nodes: list[dict], links: list[dict]) -> list[dict]:
    by_id = {n["id"]: n for n in nodes}
    indegree = dict.fromkeys(by_id, 0)
    outgoing: dict = {i: [] for i in by_id}
    for link in links:
        a, b = _end(link, "from").get("node"), _end(link, "to").get("node")
        if a in by_id and b in by_id:
            indegree[b] += 1
            outgoing[a].append(b)
    queue = deque(i for i, d in indegree.items() if d == 0)
    ordered = []
    while queue:
        current = queue.popleft()
        ordered.append(by_id[current])
        for target in outgoing[current]:
            indegree[target] -= 1
            if indegree[target] == 0:
                queue.append(target)
    if len(ordered) != len(by_id):
        stuck = next(i for i, d in indegree.items() if d > 0)
        raise NodeError(stuck, "The rules go around in a loop.")
    return ordered


def _lift(fn, check, settings, ins):
    """Run an elementwise ``fn`` on scalars; over columns (a scalar broadcasts) once per row."""
    columns = [v for values in ins.values() for v in values if isinstance(v, Column)]
    if not columns:
        if check:
            check(settings, ins)
        return fn(settings, ins)
    if len({c.list_id for c in columns}) > 1:
        raise RuleError("combines rows of two different lists.")
    out = []
    for i in range(len(columns[0].values)):
        row = {
            port: [v.values[i] if isinstance(v, Column) else v for v in values]
            for port, values in ins.items()
        }
        if check:
            check(settings, row)
        out.append(fn(settings, row))
    return Column(columns[0].list_id, out)


def _wiring(links: list[dict]) -> dict:
    wired: dict = {}
    for link in links:
        to = _end(link, "to")
        wired.setdefault((to.get("node"), to.get("port")), []).append(_end(link, "from"))
    return wired


def _inputs(node: dict, spec, wired: dict, outputs: dict) -> dict:
    """The values wired into each input port of ``node``, in link order."""
    ins = {}
    for port in catalogue.ports_of(node):
        if port.dir != "in":
            continue
        values = []
        for source in wired.get((node["id"], port.id), ()):
            produced = outputs.get(source.get("node"), {})
            if source.get("port") in produced:
                value = produced[source["port"]]
                # An unrecorded time (None) is 0 everywhere but at Final.
                values.append(Fraction(0) if value is None and spec.kind != "final" else value)
        ins[port.id] = values
    return ins


def _guarded(node: dict, spec, call) -> dict:
    """``call()``'s outputs; whatever goes wrong inside becomes a ``NodeError`` naming the node."""
    try:
        out = call()
        for value in out.values():
            check_size(value)
        return out
    except TooLarge as error:
        raise NodeError(
            node["id"], f"The value of “{node.get('label') or spec.label}” is too large."
        ) from error
    except RuleError as error:
        raise NodeError(node["id"], f"“{node.get('label') or spec.label}” {error}") from error
    except Exception as error:  # a node must name itself, whatever went wrong inside it
        raise NodeError(node["id"], f"{type(error).__name__}: {error}") from error


def _settings(node: dict) -> dict:
    settings = node.get("settings")
    return settings if isinstance(settings, dict) else {}


def apply_node(node: dict, ins: dict, run_value, strict: bool) -> dict:
    """The outputs of one node for one run."""
    node_type, settings = node.get("type"), _settings(node)
    if node_type == "list":
        return list_columns(node, run_value)
    if node_type in ELEMENTWISE:
        result = _lift(
            ELEMENTWISE[node_type], STRICT.get(node_type) if strict else None, settings, ins
        )
        return {next(p.id for p in catalogue.ports_of(node) if p.dir == "out"): result}
    return NODE_FUNCS[node_type](settings, ins, run_value)


def evaluate(graph: dict, run: dict, *, strict: bool = False) -> Result:
    """Score ``run``. ``strict`` (the dry run) also refuses what judging forgives: a zero divisor."""
    graph = model.read(graph)
    nodes, links = graph["nodes"], graph["links"]
    wired = _wiring(links)
    outputs: dict = {}
    breakdown: list[dict] = []
    final_out = None
    for node in _order(nodes, links):
        node_id = node["id"]
        spec = catalogue.NODE_TYPES.get(node.get("type"))
        if spec is None:
            outputs[node_id] = {}
            continue
        ins = _inputs(node, spec, wired, outputs)
        out = _guarded(node, spec, partial(apply_node, node, ins, run.get(node_id), strict))
        outputs[node_id] = out
        if spec.kind == "final":
            final_out = out
        elif spec.kind == "calc":
            _note(breakdown, node, out)
    if final_out is None:
        return Result(0, 0, None, breakdown)
    return Result(final_out["score"], final_out["raw"], final_out["time"], breakdown)


def _best(ins: dict) -> dict:
    return {"best": best_of(list(ins.values()))}


def evaluate_scores(
    graph: dict, runs: dict, *, strict: bool = False, node_outputs: dict | None = None
) -> dict:
    """The ``result`` of a scoring graph for every team: ``{team key: Fraction}``.

    ``runs`` is ``{team key: {input node id: value}}``. All teams go through the graph node by node,
    because a Normalize in mode ``best`` compares a team with the others.

    ``node_outputs`` (``{team key: {node id: {port: value}}}``) reads and pins: a node it holds for
    a team is not computed (its outputs are taken as given), and every other node's outputs are
    added to it, for the caller to read per-node values.
    """
    graph = model.read(graph)
    nodes, links = graph["nodes"], graph["links"]
    wired = _wiring(links)
    outputs: dict = node_outputs if node_outputs is not None else {}
    for team in runs:
        outputs.setdefault(team, {})
    final_id = None
    for node in _order(nodes, links):
        node_id = node["id"]
        spec = catalogue.NODE_TYPES.get(node.get("type"))
        if spec is None:
            for team in runs:
                outputs[team][node_id] = {}
            continue
        ins = {team: _inputs(node, spec, wired, outputs[team]) for team in runs}
        shared = None
        if node["type"] == "normalize":
            shared = _guarded(node, spec, partial(_best, ins))["best"]
        for team, run in runs.items():
            if node_id in outputs[team]:
                continue
            run_value = shared if shared is not None else run.get(node_id)
            outputs[team][node_id] = _guarded(
                node, spec, partial(apply_node, node, ins[team], run_value, strict)
            )
        if spec.kind == "final":
            final_id = node_id
    return {team: outputs[team][final_id]["score"] if final_id else Fraction(0) for team in runs}


# Calculation nodes whose single number is not a result worth listing.
_NOT_NOTED = {"number", "round"}


def _note(breakdown: list[dict], node: dict, out: dict) -> None:
    """One entry per calculation node with a single, non-zero number."""
    if node.get("type") in _NOT_NOTED or len(out) != 1:
        return
    value = next(iter(out.values()))
    if isinstance(value, bool) or not isinstance(value, Fraction) or value == 0:
        return
    breakdown.append(
        {
            "node": node["id"],
            "label": node.get("label") or node["type"],
            "kind": "number",
            "value": to_json(value),
        }
    )


def evaluate_answer(graph: dict, facts: dict, *, strict: bool = False) -> tuple[bool, dict]:
    """The answer of an election rule for one person, and what every node gave.

    ``facts`` is ``{input node id: value}``. Returns ``(yes or no, {node id: {port: value}})``; a
    graph without a final node answers no. Raises ``NodeError`` like ``evaluate``.
    """
    graph = model.read(graph)
    nodes, links = graph["nodes"], graph["links"]
    wired = _wiring(links)
    outputs: dict = {}
    answer = False
    for node in _order(nodes, links):
        node_id = node["id"]
        spec = catalogue.NODE_TYPES.get(node.get("type"))
        if spec is None:
            outputs[node_id] = {}
            continue
        ins = _inputs(node, spec, wired, outputs)
        out = _guarded(node, spec, partial(apply_node, node, ins, facts.get(node_id), strict))
        outputs[node_id] = out
        if spec.kind == "final":
            answer = out.get("answer") is True
    return answer, outputs
