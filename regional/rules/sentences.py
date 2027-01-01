"""An election rule as a sentence, read from its graph.

The graph is read back from its final box into a tree of conditions (a fact, a comparison of
a fact with a fixed number, And, Or, Not), and the tree is put into words. The default rules
come out as the sentences people know them by; any other graph gets a sentence that says the
same as the graph, if a plainer one. Total: a graph that cannot be worked out gets a
sentence that says so.
"""

from dataclasses import dataclass, field

from core.rule_graph import model
from core.rule_graph.catalogue import COMPARE_OPS, NODE_TYPES
from regional.rules import defaults
from regional.rules.facts import FACT_TYPES
from regional.rules.words import Words, flipped, number

UNREADABLE = "This rule cannot be worked out: {}"
NOBODY = "Nobody: nothing is wired into the result."


@dataclass(frozen=True)
class Cond:
    """One condition: ``kind`` is ``fact``, ``and``, ``or`` or ``not``."""

    kind: str
    #: A fact: what it asks for after "they"; and after "somebody who", when it can be said so.
    they: str = ""
    who: str = ""
    #: The box a fact was read from.
    node: dict = field(default_factory=dict)
    parts: tuple = ()


class _Reader:
    def __init__(self, graph: dict, words: Words):
        self.words = words
        self.nodes = {node["id"]: node for node in graph["nodes"]}
        self.into: dict[tuple, list] = {}
        for link in graph["links"]:
            end = (link["to"]["node"], link["to"]["port"])
            self.into.setdefault(end, []).append((link["from"]["node"], link["from"]["port"]))

    def sources(self, node: dict, port: str) -> list:
        return [s for s in self.into.get((node["id"], port), []) if s[0] in self.nodes]

    def read(self, source) -> Cond:
        node = self.nodes[source[0]]
        kind = node.get("type")
        if kind in ("and", "or"):
            parts = []
            for each in self.sources(node, "inputs"):
                part = self.read(each)
                parts.extend(part.parts if part.kind == kind else [part])
            return parts[0] if len(parts) == 1 else Cond(kind, parts=tuple(parts))
        if kind == "not":
            inner = self.sources(node, "in")
            if inner:
                return Cond("not", parts=(self.read(inner[0]),))
        if kind == "compare":
            return self._compare(node)
        asked = self.words.asks(node) if kind in FACT_TYPES else None
        if asked:
            return Cond("fact", they=asked[1], who=asked[0], node=node)
        return Cond("fact", they=f"“{_label(node)}” says yes", node=node)

    def _compare(self, node: dict) -> Cond:
        op = node["settings"].get("op")
        op = op if op in COMPARE_OPS else "gt"
        a, b = (self.sources(node, port) for port in ("a", "b"))
        if not a or not b:
            return Cond("fact", they=f"“{_label(node)}” says yes", node=node)
        a, b = self.nodes[a[0][0]], self.nodes[b[0][0]]
        for fact, limit, way in ((a, b, op), (b, a, flipped(op))):
            if limit.get("type") == "number":
                asked = self.words.asks_count(fact, way, number(limit["settings"].get("value")))
                if asked:
                    return Cond("fact", they=asked[1], who=asked[0], node=node)
        they = f"{self.words.quantity(a)} {self.words.compares(op)} {self.words.quantity(b)}"
        return Cond("fact", they=they, node=node)


def _label(node: dict) -> str:
    spec = NODE_TYPES.get(node.get("type"))
    return str(node.get("label") or (spec.label if spec else node.get("type")))


def _they(cond: Cond, depth: int = 0) -> str:
    """A condition after "if": "they have a part in the region and one of these is true: ..."."""
    if cond.kind == "fact":
        return cond.they
    if cond.kind == "not":
        return f"it is not true that {_they(cond.parts[0], depth + 2)}"
    if cond.kind == "and":
        text = " and ".join(_they(part, depth + 1) for part in cond.parts)
    else:
        text = "one of these is true: " + ", or ".join(
            _they(part, depth + 1) for part in cond.parts
        )
    return f"({text})" if depth >= 2 else text


def _stand(cond: Cond) -> str:
    if cond.kind == "fact" and cond.who:
        return f"Somebody who {cond.who}."
    if cond.kind == "and":
        lead = next((part for part in cond.parts if part.kind == "fact" and part.who), None)
        if lead:
            rest = tuple(part for part in cond.parts if part is not lead)
            then = rest[0] if len(rest) == 1 else Cond("and", parts=rest)
            return f"Somebody who {lead.who}, if {_they(then)}."
    return f"Anybody, if {_they(cond)}."


def _votes(cond: Cond, final: dict, words: Words) -> str:
    by_team = final["settings"].get("votes") == "team"
    team = cond.node if cond.kind == "fact" and cond.node.get("type") == "team_mentor" else None
    if by_team and team:
        which = words.team(team["settings"]).removeprefix("a confirmed team")
        return (
            f"Each team{which} that its institution has confirmed, when a site admin has "
            "confirmed the institution. One vote for each team, cast by its mentor."
        )
    if cond.kind == "fact" and cond.who:
        who = f"Everybody who {cond.who} when voting opens."
    else:
        who = f"Everybody for whom this is true when voting opens: {_they(cond)}."
    if by_team:
        teams = words.team({"league": "election"})[2:]
        return f"{who} One vote for each {teams} that the person mentors."
    return f"{who} One vote each."


def sentence(key: str, graph) -> str:
    """What the rule ``key`` says, as ``graph`` has it."""
    rule = defaults.BY_KEY[key]
    broken = defaults.unusable(key, graph)
    if broken:
        return UNREADABLE.format(broken)
    graph = model.read(graph)
    words = Words.for_kind(rule.kind)
    reader = _Reader(graph, words)
    final = next(n for n in graph["nodes"] if NODE_TYPES[n["type"]].kind == "final")
    wired = reader.sources(final, "answer")
    if not wired:
        return NOBODY
    try:
        cond = reader.read(wired[0])
        return _stand(cond) if rule.what == defaults.STAND else _votes(cond, final, words)
    except RecursionError:  # a graph far deeper than the editor lets one be
        return "This rule is too long to be put into one sentence. Open the graph to read it."
