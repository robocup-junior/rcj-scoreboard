"""The exact graph evaluator: Kahn order over the links, caps on the way, one breakdown entry per node."""

from collections import deque
from dataclasses import dataclass, field
from fractions import Fraction

from rescue.rules.graph import catalogue, model
from rescue.rules.graph.nodes import NODE_FUNCS

_NEUTRAL = {"points": 0, "count": 0, "factor": 1}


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


def _capped(value, cap):
    numeric = isinstance(value, int | Fraction) and not isinstance(value, bool)
    if numeric and isinstance(cap, int) and not isinstance(cap, bool) and value > cap:
        return cap
    return value


def evaluate(graph: dict, run: dict) -> Result:
    graph = model.read(graph)
    nodes, links = graph["nodes"], graph["links"]
    outputs: dict = {}
    breakdown: list[dict] = []
    final_out = None
    for node in _order(nodes, links):
        node_id = node["id"]
        fn = NODE_FUNCS.get(node.get("type"))
        if fn is None:
            outputs[node_id] = {}
            continue
        ins = {p.id: [] for p in catalogue.ports_of(node) if p.dir == "in"}
        for link in links:
            to = _end(link, "to")
            if to.get("node") != node_id or to.get("port") not in ins:
                continue
            source = _end(link, "from")
            produced = outputs.get(source.get("node"), {})
            if source.get("port") not in produced:
                continue
            settings = link.get("settings")
            cap = settings.get("cap") if isinstance(settings, dict) else None
            value = produced[source["port"]]
            ins[to["port"]].append(_capped(value, cap) if cap is not None else value)
        settings = node.get("settings")
        try:
            out = fn(settings if isinstance(settings, dict) else {}, ins, run.get(node_id))
        except Exception as error:  # a node must name itself, whatever went wrong inside it
            raise NodeError(node_id, f"{type(error).__name__}: {error}") from error
        outputs[node_id] = out
        spec = catalogue.NODE_TYPES.get(node.get("type"))
        if spec.kind == "final":
            final_out = out
        elif spec.kind == "calc":
            _note(breakdown, node, out)
    if final_out is None:
        return Result(0, 0, None, breakdown)
    return Result(final_out["score"], final_out["raw"], final_out["time"], breakdown)


def _note(breakdown: list[dict], node: dict, out: dict) -> None:
    ports = [p for p in catalogue.ports_of(node) if p.dir == "out"]
    if not ports or ports[0].type not in _NEUTRAL or ports[0].id not in out:
        return
    value = out[ports[0].id]
    if value == _NEUTRAL[ports[0].type]:
        return
    breakdown.append(
        {
            "node": node["id"],
            "label": node.get("label") or node["type"],
            "kind": ports[0].type,
            "value": to_json(value),
        }
    )
