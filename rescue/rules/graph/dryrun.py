"""Sample runs built from a graph's input nodes alone, and the Save-time dry run on them.

``problems`` never raises: a graph the evaluator cannot run comes back as ``dry-run`` problems,
naming the node when the evaluator knows it.
"""

import logging
from itertools import islice, product

from rescue.rules.graph import model
from rescue.rules.graph.catalogue import NODE_TYPES
from rescue.rules.graph.check import Problem, check, errors
from rescue.rules.graph.evaluate import NodeError, evaluate
from rescue.rules.graph.nodes import RuleError
from rescue.rules.graph.units import whole

logger = logging.getLogger(__name__)

#: How every dry-run problem starts; scoring strips it, as its own refusal already says so.
CANNOT_SCORE = "The rules cannot be scored: "
MAX_ROWS = 12
_FALLBACK_MAX = 3


def _inputs(graph) -> list[dict]:
    try:
        nodes = model.read(graph)["nodes"]
    except model.GraphFormatError:
        return []
    return [
        n
        for n in nodes
        if isinstance(n.get("id"), str)
        and isinstance(n.get("type"), str)
        and n["type"] in NODE_TYPES
        and NODE_TYPES[n["type"]].kind == "input"
    ]


def _settings(node) -> dict:
    return node["settings"] if isinstance(node.get("settings"), dict) else {}


def _choice_keys(field) -> list:
    options = field.get("options")
    keys = (
        [o.get("key") for o in options if isinstance(o, dict)] if isinstance(options, list) else []
    )
    return keys or [""]


def _rows(node, *, full: bool) -> list[dict]:
    fields = _settings(node).get("fields")
    fields = [f for f in fields if isinstance(f, dict)] if isinstance(fields, list) else []
    choices = [f for f in fields if f.get("kind") == "choice"]
    rows = []
    for combo in islice(product(*(_choice_keys(f) for f in choices)), MAX_ROWS):
        row = {f.get("key"): key for f, key in zip(choices, combo, strict=True)}
        for f in fields:
            kind = f.get("kind")
            if kind == "tick":
                row[f.get("key")] = full
            elif kind in ("count", "capped"):
                row[f.get("key")] = whole(f.get("max"), _FALLBACK_MAX) if full else 1
            elif kind == "number":
                row[f.get("key")] = 2 if full else 0
        rows.append(row)
    return rows


def _fill(node, *, full: bool, index: int):
    """The value one input holds in a filled run; ``full`` records everything, else every other input."""
    kind, settings = node["type"], _settings(node)
    if kind == "tick":
        return full or index % 2 == 0
    if kind == "ticks":
        return [{"done": True}, {"done": full}]
    if kind in ("count", "capped"):
        return whole(settings.get("max"), _FALLBACK_MAX) if full else 1
    if kind == "list":
        return _rows(node, full=full)
    return 1  # time


def sample_runs(graph) -> list[dict]:
    """Everything recorded; nothing recorded; a mixed run (zeros, half the ticks, no time on odd inputs)."""
    inputs = _inputs(graph)
    mixed = {
        n["id"]: _fill(n, full=False, index=i)
        for i, n in enumerate(inputs)
        if n["type"] != "time" or i % 2 == 0
    }
    return [{n["id"]: _fill(n, full=True, index=i) for i, n in enumerate(inputs)}, {}, mixed]


def problems(graph) -> list[Problem]:
    try:
        model.read(graph)
    except model.GraphFormatError as error:
        return [Problem("error", "dry-run", str(error))]
    found: dict = {}
    for run in sample_runs(graph):
        try:
            evaluate(graph, run, strict=True)
        except NodeError as error:
            if not isinstance(error.__cause__, (RuleError, type(None))):
                logger.exception("Dry run of a rule graph failed in a node")  # an engine fault
            found.setdefault(error.node_id, f"{CANNOT_SCORE}{error}")
        except Exception as error:  # a garbled graph must come back as a problem, whatever broke
            logger.exception("Dry run of a rule graph failed")
            found.setdefault(None, f"{CANNOT_SCORE}{type(error).__name__}: {error}")
    return [
        Problem("error", "dry-run", message, [] if node_id is None else [node_id])
        for node_id, message in found.items()
    ]


def graph_problems(graph: dict) -> list[Problem]:
    """The graph check, then the dry run when the check found no error."""
    found = check(graph)
    return found if errors(found) else [*found, *problems(graph)]
