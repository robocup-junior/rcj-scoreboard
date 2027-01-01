"""The election rules of a region: which rules there are, and the default graph of each.

A rule is a graph of the rule-graph engine (``core.rule_graph``) of one of two kinds: who may
stand (``election-stand``) and who has a vote (``election-vote``). The bylaws hold the rules a
board changed (``BylawsVersion.rules``, by rule key); every other rule is the default here.
The defaults say what the Federation's bylaw template says: anybody with a part in the region
may stand, a chair for at most two terms in a row with a year's break after them; a branch's
board members elect its chair, a league's confirmed teams its representative, and the whole
board decides a motion.

This module reads no table, so the models can import it.
"""

import copy
from dataclasses import dataclass

from core.rule_graph import model
from core.rule_graph.check import Problem
from core.rule_graph.dryrun import graph_problems

#: A chair serves at most this many terms in a row (Bylaw Template, Art. 4.2) ...
CHAIR_TERMS_IN_A_ROW = 2
#: ... and may stand again this many years after the last of them ended.
CHAIR_BREAK_YEARS = 1

CHAIR, LEAGUE_REP, MOTION = "chair", "league_rep", "motion"  # ``Election.Kind``
STAND, VOTE = "stand", "vote"


@dataclass(frozen=True)
class Rule:
    key: str
    #: The kind of vote the rule is for (``Election.Kind``).
    kind: str
    #: ``stand`` (who may be a candidate) or ``vote`` (who has a vote).
    what: str
    title: str

    @property
    def scope(self) -> str:
        """The graph's kind in the engine (``graph["league"]``)."""
        return model.STAND if self.what == STAND else model.VOTE

    @property
    def short(self) -> str:
        return "Who may stand" if self.what == STAND else "Who votes"


RULES = (
    Rule("chair_stand", CHAIR, STAND, "Who may stand as chair"),
    Rule("chair_vote", CHAIR, VOTE, "Who votes for a chair"),
    Rule("league_rep_stand", LEAGUE_REP, STAND, "Who may stand as league representative"),
    Rule("league_rep_vote", LEAGUE_REP, VOTE, "Who votes for a league representative"),
    # A motion has no candidates, so it has no rule on who may stand.
    Rule("motion_vote", MOTION, VOTE, "Who votes on a motion"),
)
BY_KEY = {rule.key: rule for rule in RULES}
#: The rules as the pages group them: a heading, then the rules of that kind of vote.
GROUPS = (
    ("Chair of a branch", CHAIR),
    ("Representative of a league", LEAGUE_REP),
    ("Motion", MOTION),
)


def rule_for(kind: str, what: str) -> Rule | None:
    return next((rule for rule in RULES if rule.kind == kind and rule.what == what), None)


# ---- the default graphs ---------------------------------------------------------------------

_CHAIR_SEAT = {"role": "chair", "branch": "election", "league": "any"}


def _node(node_id, type_, label, x, y, **settings) -> dict:
    return {
        "id": node_id,
        "type": type_,
        "label": label,
        "settings": settings,
        "pos": {"x": x, "y": y},
    }


def _links(*wires) -> list[dict]:
    """``("a.port", "b.port", type)`` wires as the editor stores links."""
    links = []
    for number, (source, target, type_) in enumerate(wires, 1):
        (a, a_port), (b, b_port) = source.split("."), target.split(".")
        links.append(
            {
                "id": f"l{number}",
                "type": type_,
                "from": {"node": a, "port": a_port},
                "to": {"node": b, "port": b_port},
            }
        )
    return links


def _graph(rule: Rule, nodes: list[dict], links: list[dict]) -> dict:
    return {
        "format": model.FORMAT,
        "version": model.VERSION,
        "name": rule.title,
        "league": rule.scope,
        "nodes": nodes,
        "links": links,
    }


def _chair_stand(rule: Rule) -> dict:
    nodes = [
        _node(
            "terms",
            "seat_terms",
            "Terms as chair of this branch, in a row",
            40,
            40,
            **_CHAIR_SEAT,
            break_years=CHAIR_BREAK_YEARS,
        ),
        _node("limit", "number", "Most terms in a row", 40, 170, value=str(CHAIR_TERMS_IN_A_ROW)),
        _node("fewer", "compare", "Fewer terms than the most", 340, 80, op="lt"),
        _node(
            "years",
            "seat_years",
            "Years since the last term as chair ended",
            40,
            290,
            **_CHAIR_SEAT,
        ),
        _node("pause", "number", "Years of break", 40, 420, value=str(CHAIR_BREAK_YEARS)),
        _node("rested", "compare", "The break is over", 340, 330, op="gte"),
        _node("either", "or", "Or", 600, 200),
        _node("part", "region_part", "Has a part in the region", 340, 520),
        _node("both", "and", "And", 820, 340),
        _node("final", "may_stand", "May stand", 1040, 340),
    ]
    links = _links(
        ("terms.terms", "fewer.a", "number"),
        ("limit.value", "fewer.b", "number"),
        ("years.years", "rested.a", "number"),
        ("pause.value", "rested.b", "number"),
        ("fewer.result", "either.inputs", "yesno"),
        ("rested.result", "either.inputs", "yesno"),
        ("part.has", "both.inputs", "yesno"),
        ("either.result", "both.inputs", "yesno"),
        ("both.result", "final.answer", "yesno"),
    )
    return _graph(rule, nodes, links)


def _one_fact(rule: Rule, type_: str, label: str, port: str, votes: str = "", **settings) -> dict:
    final = "may_stand" if rule.what == STAND else "has_vote"
    final_label = "May stand" if rule.what == STAND else "Has a vote"
    nodes = [
        _node("fact", type_, label, 40, 120, **settings),
        _node("final", final, final_label, 420, 120, **({"votes": votes} if votes else {})),
    ]
    return _graph(rule, nodes, _links((f"fact.{port}", "final.answer", "yesno")))


def default_graph(key: str) -> dict:
    """The default rule ``key`` as a new graph."""
    rule = BY_KEY[key]
    if key == "chair_stand":
        return _chair_stand(rule)
    if rule.what == STAND:
        return _one_fact(rule, "region_part", "Has a part in the region", "has")
    if key == "league_rep_vote":
        return _one_fact(
            rule,
            "team_mentor",
            "Is the mentor of a confirmed team of this league",
            "is",
            "team",
            league="election",
        )
    branch = "election" if key == "chair_vote" else "any"
    label = "Holds a seat in this branch" if key == "chair_vote" else "Holds a seat on the board"
    return _one_fact(
        rule, "seat_now", label, "holds", "one", role="any", branch=branch, league="any"
    )


def graph_of(rules, key: str) -> dict:
    """The rule ``key`` of a bylaws version's ``rules``: the board's own graph where it has
    one, else the default. What is stored is returned as it is; ``unusable`` says whether it
    can be worked out."""
    stored = rules.get(key) if isinstance(rules, dict) else None
    return copy.deepcopy(stored) if stored is not None else default_graph(key)


def is_default(key: str, graph) -> bool:
    """Whether ``graph`` says what the default rule says (where its boxes are drawn is no
    difference)."""
    return model.canonical(graph) == model.canonical(default_graph(key))


def same(key: str, old_rules, new_rules) -> bool:
    """Whether two versions' ``rules`` hold the same rule ``key``."""
    return model.canonical(graph_of(old_rules, key)) == model.canonical(graph_of(new_rules, key))


def problems(key: str, graph) -> list:
    """Everything the engine's check and dry run find in ``graph`` as the rule ``key``; a graph
    of another kind is one problem. Total: any JSON in, problems out."""
    scope = BY_KEY[key].scope
    if not isinstance(graph, dict) or graph.get("league") != scope:
        return [Problem("error", "format", "This is not a graph of an election rule of this kind.")]
    return graph_problems(graph)


def unusable(key: str, graph) -> str:
    """Why the rule cannot be worked out, as a sentence; empty when it can."""
    found = [p for p in problems(key, graph) if p.level == "error" and p.blocking]
    return found[0].message if found else ""
