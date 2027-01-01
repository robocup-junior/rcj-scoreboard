"""What the RoboCup Federation requires of a region's election rules.

The Federation's procedures ask that league representatives represent the teams of their league
and region, that the board elects the chair, and that a chair is re-elected once at most and
then takes a break (the required clause ``chair_term`` of ``regional.bylaws.clauses``). Each
requirement here is a check on one rule. Two are read from the rule's graph without asking it
about anybody: which facts the answer depends on, and how votes are counted. The third depends
on the numbers in the graph, so the rule is asked once about an invented person. A rule set that fails a check is saved all the same; the bylaws
keep the keys of the failed checks with the required clauses that a hand-written text changes
(``BylawsVersion.changed_clauses``), and the draft and the motion show a red warning.

A check is a floor, not a proof: a rule can depend on the right fact and still go against the
procedures. The board sends a draft to the Federation for that.

This module reads no table, so the models can import it.
"""

from collections.abc import Callable
from dataclasses import dataclass

from core.rule_graph.catalogue import NODE_TYPES
from core.rule_graph.evaluate import NodeError, evaluate_answer
from regional.rules import defaults


@dataclass(frozen=True)
class Requirement:
    #: How the failed check is kept in ``changed_clauses``; no required clause has this key.
    key: str
    #: The rule it is a check on.
    rule: str
    #: What the Federation requires, as a sentence.
    stands_for: str
    #: What the rule must do to pass, as the rest of "The rule must ...".
    must: str
    passes: Callable[[dict], bool]

    @property
    def rule_title(self) -> str:
        return defaults.BY_KEY[self.rule].title


def _final(graph: dict) -> dict | None:
    return next((n for n in graph["nodes"] if n.get("type") in ("may_stand", "has_vote")), None)


def depends_on(graph: dict) -> list[dict]:
    """The boxes the answer of ``graph`` depends on: everything a wire leads from to the
    final box, through any boxes between."""
    final = _final(graph)
    if final is None:
        return []
    nodes = {n["id"]: n for n in graph["nodes"]}
    feeders: dict[str, list[str]] = {}
    for link in graph["links"]:
        feeders.setdefault(link["to"]["node"], []).append(link["from"]["node"])
    seen, stack = {final["id"]}, [final["id"]]
    while stack:
        for source in feeders.get(stack.pop(), ()):
            if source not in seen and source in nodes:
                seen.add(source)
                stack.append(source)
    return [nodes[i] for i in seen if i != final["id"]]


def _teams_elect(graph: dict) -> bool:
    final = _final(graph)
    mentors = any(
        n["type"] == "team_mentor" and n["settings"].get("league") == "election"
        for n in depends_on(graph)
    )
    return mentors and final is not None and final["settings"].get("votes") == "team"


def _board_elects(graph: dict) -> bool:
    return any(n["type"] == "seat_now" for n in depends_on(graph))


def _chair_takes_a_break(graph: dict) -> bool:
    """Asked about somebody who has everything a rule can ask for, and who has just been chair
    for two terms in a row, the rule must say no. This one cannot be seen from the boxes
    alone (the numbers they are compared with decide), so the rule is worked out once."""
    facts = {
        n["id"]: _AFTER_TWO_TERMS.get(n["type"], True)
        for n in graph["nodes"]
        if NODE_TYPES[n["type"]].kind == "input"
    }
    try:
        return not evaluate_answer(graph, facts)[0]
    except NodeError:
        return False


_AFTER_TWO_TERMS = {"seat_terms": 2, "seat_years": {"years": 0, "ever": True, "running": False}}


REQUIRED = (
    Requirement(
        "rules_chair_stand",
        "chair_stand",
        "a chair is re-elected once at most, and then takes a break.",
        "say no to somebody who has just been chair for two terms in a row.",
        _chair_takes_a_break,
    ),
    Requirement(
        "rules_league_rep_vote",
        "league_rep_vote",
        "democratic processes ensure that the league representatives still represent the teams "
        "of their league in the region.",
        "ask whether the person is the mentor of a confirmed team of the election's league, "
        "and give one vote for each team.",
        _teams_elect,
    ),
    Requirement(
        "rules_chair_vote",
        "chair_vote",
        "the board elects the chair.",
        "ask whether the person holds a seat on the board now.",
        _board_elects,
    ),
)
BY_KEY = {requirement.key: requirement for requirement in REQUIRED}


def failed(rules) -> list[str]:
    """The keys of the requirements that a bylaws version's ``rules`` do not meet. A rule that
    cannot be worked out meets none."""
    return [requirement.key for requirement in REQUIRED if not met(requirement, rules)]


def met(requirement: Requirement, rules) -> bool:
    graph = defaults.graph_of(rules, requirement.rule)
    if defaults.unusable(requirement.rule, graph):
        return False
    return requirement.passes(graph)


def failed_by(key: str, graph) -> list[Requirement]:
    """The requirements on the rule ``key`` that ``graph`` does not meet."""
    return [r for r in REQUIRED if r.rule == key and not met(r, {key: graph})]
