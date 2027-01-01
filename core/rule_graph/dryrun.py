"""Sample runs built from a graph's input nodes alone, and the Save-time dry run on them.

``problems`` never raises: a graph the evaluator cannot run comes back as ``dry-run`` problems,
naming the node when the evaluator knows it.
"""

import logging
from fractions import Fraction
from itertools import islice, product

from core.rule_graph import catalogue, model
from core.rule_graph.catalogue import NODE_TYPES
from core.rule_graph.check import Problem, analyse, errors
from core.rule_graph.evaluate import NodeError, evaluate, evaluate_answer, evaluate_scores
from core.rule_graph.nodes import RuleError
from core.rule_graph.units import parse_decimal, whole

logger = logging.getLogger(__name__)

#: How every dry-run problem starts; scoring strips it, as its own refusal already says so.
CANNOT_SCORE = "The rules cannot be scored: "
CANNOT_ANSWER = "The rule cannot be worked out: "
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


_SYNTHETIC_QUESTIONS = 3


def _top(question) -> Fraction:
    try:
        return parse_decimal(question.get("top"))
    except ValueError:
        return Fraction(_SYNTHETIC_QUESTIONS)


def _synthetic_assessed(node, team: int) -> dict:
    """The item's own questions (else three) filled by 3 judges, 5 judges, none for team 0, 1, 2."""
    rows = catalogue.form_questions(node) or [
        {"key": f"q{i}", "top": _SYNTHETIC_QUESTIONS} for i in range(_SYNTHETIC_QUESTIONS)
    ]
    judges = (3, 5, 0)[team]
    questions = [
        {
            "key": row["key"],
            "ratings": [min(Fraction(1 + (q + j) % 3), _top(row)) for j in range(judges)],
            "top": _top(row),
        }
        for q, row in enumerate(rows)
    ]
    return {
        "factor": (Fraction(1), Fraction(3, 4), Fraction(0))[team],  # on time, 25 % late, all lost
        "questions": questions,
        "max": sum((q["top"] for q in questions), Fraction(0)),
    }


def _synthetic_value(node, team: int):
    """What one input holds for team 0, 1 or 2 of the scoring dry run."""
    kind = node["type"]
    if kind == "assessed":
        return _synthetic_assessed(node, team)
    if kind == "competition":
        return {"score": Fraction(team * 40), "max": Fraction(100)}
    if kind == "hand":
        return None if team == 2 else Fraction(team + 1)  # one team without a typed score
    return Fraction(team + 1)


def scoring_runs(graph) -> list[dict]:
    """Three teams with a filled item (3 judges, 5 judges, none) and values; then every input unrecorded."""
    inputs = _inputs(graph)
    filled = {team: {n["id"]: _synthetic_value(n, team) for n in inputs} for team in range(3)}
    return [filled, {team: {} for team in range(3)}]


def _scoring_problems(graph) -> dict:
    found: dict = {}
    for runs in scoring_runs(graph):
        try:
            evaluate_scores(graph, runs, strict=True)
        except NodeError as error:
            found.setdefault(error.node_id, f"{CANNOT_SCORE}{error}")
    return found


def election_runs(graph) -> list[dict]:
    """A person every fact is true of, with two terms and a break of two years; and one with none."""
    everything = {"seat_terms": 2, "seat_years": {"years": 2, "ever": True}}
    return [{n["id"]: everything.get(n["type"], True) for n in _inputs(graph)}, {}]


def _election_problems(graph) -> dict:
    found: dict = {}
    for run in election_runs(graph):
        try:
            evaluate_answer(graph, run, strict=True)
        except NodeError as error:
            found.setdefault(error.node_id, f"{CANNOT_ANSWER}{error}")
        except Exception as error:  # a garbled graph must come back as a problem, whatever broke
            logger.exception("Dry run of an election rule failed")
            found.setdefault(None, f"{CANNOT_ANSWER}{type(error).__name__}: {error}")
    return found


def problems(graph) -> list[Problem]:
    try:
        league = model.read(graph).get("league")
    except model.GraphFormatError as error:
        return [Problem("error", "dry-run", str(error))]
    scoring = league in model.SCORING_SCOPES
    if league in model.ELECTION_SCOPES:
        return [
            Problem("error", "dry-run", message, [] if node_id is None else [node_id])
            for node_id, message in _election_problems(graph).items()
        ]
    found: dict = {}
    for run in [] if scoring else sample_runs(graph):
        try:
            evaluate(graph, run, strict=True)
        except NodeError as error:
            if not isinstance(error.__cause__, (RuleError, type(None))):
                logger.exception("Dry run of a rule graph failed in a node")  # an engine fault
            found.setdefault(error.node_id, f"{CANNOT_SCORE}{error}")
        except Exception as error:  # a garbled graph must come back as a problem, whatever broke
            logger.exception("Dry run of a rule graph failed")
            found.setdefault(None, f"{CANNOT_SCORE}{type(error).__name__}: {error}")
    if scoring:
        try:
            found = _scoring_problems(graph)
        except Exception as error:  # a garbled graph must come back as a problem, whatever broke
            logger.exception("Dry run of a scoring graph failed")
            found = {None: f"{CANNOT_SCORE}{type(error).__name__}: {error}"}
    return [
        Problem("error", "dry-run", message, [] if node_id is None else [node_id])
        for node_id, message in found.items()
    ]


def graph_analysis(graph: dict) -> tuple[list[Problem], list[str]]:
    """The graph check, then the dry run when the check found no error; with the check's row nodes."""
    found, rows = analyse(graph)
    return (found if errors(found) else [*found, *problems(graph)]), rows


def graph_problems(graph: dict) -> list[Problem]:
    return graph_analysis(graph)[0]
