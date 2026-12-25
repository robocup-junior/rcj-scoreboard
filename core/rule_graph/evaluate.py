"""The exact graph evaluator: the nodes in wiring order, elementwise nodes lifted over columns."""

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
    assessed_values,
    best_of,
    check_size,
    list_columns,
)
from core.rule_graph.wiring import Wiring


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


def _inputs(node_id, ports, wiring: Wiring, outputs: dict, unrecorded) -> dict:
    """The values wired into each of the input ``ports`` of a node, in link order; ``unrecorded``
    stands for a time that was not recorded."""
    ins = {}
    for port_id in ports:
        ins[port_id] = values = []
        for link in wiring.into.get((node_id, port_id), ()):
            source = link["from"]
            produced = outputs.get(source["node"], {})
            if source["port"] in produced:
                value = produced[source["port"]]
                values.append(unrecorded if value is None else value)
    return ins


def _guarded(node: dict, call) -> dict:
    """``call()``'s outputs; whatever goes wrong inside becomes a ``NodeError`` naming the node."""
    try:
        out = call()
        for value in out.values():
            check_size(value)
        return out
    except TooLarge as error:
        raise NodeError(
            node["id"], f"The value of “{catalogue.label_of(node)}” is too large."
        ) from error
    except RuleError as error:
        raise NodeError(node["id"], f"“{catalogue.label_of(node)}” {error}") from error
    except Exception as error:  # a node must name itself, whatever went wrong inside it
        raise NodeError(node["id"], f"{type(error).__name__}: {error}") from error


def apply_node(node: dict, ins: dict, run_value, strict: bool) -> dict:
    """The outputs of one node for one run."""
    node_type, settings = node["type"], node["settings"]
    if node_type == "list":
        return list_columns(node, run_value)
    if node_type == "assessed":
        return assessed_values(node, run_value)
    if node_type in ELEMENTWISE:
        result = _lift(
            ELEMENTWISE[node_type], STRICT.get(node_type) if strict else None, settings, ins
        )
        return {next(p.id for p in catalogue.ports_of(node) if p.dir == "out"): result}
    return NODE_FUNCS[node_type](settings, ins, run_value)


def _work_out(graph: dict, runs: dict, outputs: dict, strict: bool) -> list[dict]:
    """Fill ``outputs`` with every node's outputs for every run; returns the nodes in the order worked
    out. All runs go through the graph node by node: a Normalize in mode ``best`` compares them."""
    for run in runs:
        outputs.setdefault(run, {})
    nodes = {n["id"]: n for n in graph["nodes"]}
    wiring = Wiring(graph["links"])
    ordered = wiring.order(nodes)
    if len(ordered) != len(nodes):
        stuck = next(i for i in nodes if i not in ordered)
        raise NodeError(stuck, "The rules go around in a loop.")
    for node_id in ordered:
        node = nodes[node_id]
        spec = catalogue.NODE_TYPES.get(node["type"])
        if spec is None:
            for run in runs:
                outputs[run][node_id] = {}
            continue
        ports = [p.id for p in catalogue.ports_of(node) if p.dir == "in"]
        unrecorded = None if spec.kind == "final" else Fraction(0)
        ins = {run: _inputs(node_id, ports, wiring, outputs[run], unrecorded) for run in runs}
        best = None
        if node["type"] == "normalize":
            best = _guarded(node, lambda ins=ins: {"best": best_of(list(ins.values()))})["best"]
        for run, values in runs.items():
            if node_id not in outputs[run]:
                recorded = values.get(node_id) if best is None else best
                outputs[run][node_id] = _guarded(
                    node, partial(apply_node, node, ins[run], recorded, strict)
                )
    return [nodes[i] for i in ordered]


_FINALS = {t for t, spec in catalogue.NODE_TYPES.items() if spec.kind == "final"}


def _final_of(ordered: list[dict]) -> str | None:
    return next((n["id"] for n in reversed(ordered) if n["type"] in _FINALS), None)


def evaluate(graph: dict, run: dict) -> Result:
    """Score one judged ``run``: ``{input node id: value}``."""
    outputs: dict = {}
    ordered = _work_out(model.read(graph), {"run": run}, outputs, strict=False)
    found, final = outputs["run"], _final_of(ordered)
    breakdown = [entry for n in ordered if (entry := _noted(n, found[n["id"]]))]
    if final is None:
        return Result(0, 0, None, breakdown)
    out = found[final]
    return Result(out["score"], out["raw"], out["time"], breakdown)


def evaluate_scores(
    graph: dict, runs: dict, *, strict: bool = False, node_outputs: dict | None = None
) -> dict:
    """The final score of every run: ``{run key: score}`` (a scoring graph's keys are the teams).

    ``runs`` is ``{run key: {input node id: value}}``. ``strict`` (the dry run) also refuses what
    judging forgives: a zero divisor.

    ``node_outputs`` (``{run key: {node id: {port: value}}}``) reads and pins: a node it holds for
    a run is not computed (its outputs are taken as given), and every other node's outputs are
    added to it, for the caller to read per-node values.
    """
    outputs: dict = {} if node_outputs is None else node_outputs
    final = _final_of(_work_out(model.read(graph), runs, outputs, strict))
    return {run: outputs[run][final]["score"] if final else Fraction(0) for run in runs}


# Calculation nodes whose single number is not a result worth listing.
_NOT_NOTED = {"number", "round"}


def _noted(node: dict, out: dict) -> dict | None:
    """The breakdown entry of a calculation node with a single, non-zero number."""
    spec = catalogue.NODE_TYPES.get(node["type"])
    if not spec or spec.kind != "calc" or spec.type in _NOT_NOTED or len(out) != 1:
        return None
    value = next(iter(out.values()))
    if not isinstance(value, Fraction) or value == 0:
        return None
    return {
        "node": node["id"],
        "label": node.get("label") or node["type"],
        "kind": "number",
        "value": to_json(value),
    }
