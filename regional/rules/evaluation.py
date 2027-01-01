"""Asking a rule about one person: the answer, and the reasons as sentences.

``ask`` works the rule's graph out on the person's facts (``regional.rules.facts``) and then
reads the answer back through the graph: an And that said no names its inputs that said no,
an Or that said no names all of them, and each fact box and each comparison that decided the
answer says what it found for the person. So a refusal names the boxes that refused, each
with its own sentence. A rule that cannot be worked out answers no and says so; it never
raises.
"""

from dataclasses import dataclass, field
from fractions import Fraction

from core.rule_graph import model
from core.rule_graph.catalogue import COMPARE_OPS, NODE_TYPES
from core.rule_graph.evaluate import NodeError, evaluate_answer
from core.rule_graph.units import decimal_text
from regional.models import Member
from regional.rules import defaults
from regional.rules.facts import FACT_TYPES, Book, shown
from regional.rules.words import Words, flipped, number

_MOST_BOXES = 50


@dataclass(frozen=True)
class Said:
    """What one box found for the person."""

    node: str
    label: str
    sentence: str


@dataclass
class Answer:
    yes: bool
    #: The boxes that decided the answer, in the order the graph is read.
    said: list[Said] = field(default_factory=list)
    #: ``(box name, value)`` for every fact box of the rule.
    facts: list[tuple[str, str]] = field(default_factory=list)
    #: A who-votes rule: ``one`` vote each, or one for each confirmed ``team``.
    votes: str = "one"
    #: Why the rule could not be worked out; the answer is then no.
    error: str = ""

    @property
    def reason(self) -> str:
        """The reasons as one text."""
        return self.error or " ".join(said.sentence for said in self.said)


def name_of(user) -> str:
    return Member(user=user).name


def _label(node: dict) -> str:
    spec = NODE_TYPES.get(node.get("type"))
    return str(node.get("label") or (spec.label if spec else node.get("type")))


class _Reader:
    """Reads an evaluated graph back from its final box."""

    def __init__(self, graph, outputs, facts, name, words):
        self.nodes = {node["id"]: node for node in graph["nodes"]}
        self.outputs, self.facts, self.name, self.words = outputs, facts, name, words
        self.into: dict[tuple, list] = {}
        for link in graph["links"]:
            end = (link["to"]["node"], link["to"]["port"])
            self.into.setdefault(end, []).append((link["from"]["node"], link["from"]["port"]))
        self.said: list[Said] = []
        self.seen: set = set()
        self.read_already: set = set()

    def _say(self, node: dict, sentence: str) -> None:
        if (node["id"], sentence) not in self.seen and len(self.said) < _MOST_BOXES:
            self.seen.add((node["id"], sentence))
            self.said.append(Said(node["id"], _label(node), sentence))

    def _value(self, source) -> object:
        return self.outputs.get(source[0], {}).get(source[1])

    def read(self, source) -> None:
        """Say why the output ``source`` (node id, port) has the value it has."""
        node = self.nodes.get(source[0])
        if node is None or source in self.read_already:
            return
        self.read_already.add(source)
        kind, value = node.get("type"), self._value(source)
        if kind in ("and", "or"):
            inputs = self.into.get((node["id"], "inputs"), [])
            # What decided an And that said no is what said no; an Or that said yes, what said yes.
            deciding = [s for s in inputs if bool(self._value(s)) == (kind == "or")]
            for each in deciding if bool(value) == (kind == "or") else inputs:
                self.read(each)
        elif kind == "not":
            for each in self.into.get((node["id"], "in"), []):
                self.read(each)
        elif kind == "compare":
            self._say(node, self._compared(node, bool(value)))
        elif kind in FACT_TYPES:
            self._say(node, self.words.found(node, self.name, bool(value)))
        else:
            self._say(node, f"“{_label(node)}” says {shown(value)}.")

    def _side(self, node: dict, port: str):
        sources = self.into.get((node["id"], port), [])
        return (self.nodes.get(sources[0][0]), sources[0]) if sources else (None, None)

    def _compared(self, node: dict, result: bool) -> str:
        """What a comparison found: the sentence of the fact it compares with a fixed number,
        else both numbers."""
        op = node["settings"].get("op")
        op = op if op in COMPARE_OPS else "gt"
        (a, a_source), (b, b_source) = self._side(node, "a"), self._side(node, "b")
        if a and b:
            for fact, limit, way in ((a, b, op), (b, a, flipped(op))):
                if limit.get("type") == "number":
                    sentence = self.words.found_count(
                        fact,
                        self.name,
                        self.facts.get(fact["id"]),
                        way,
                        number(limit["settings"].get("value")),
                        result,
                    )
                    if sentence:
                        return sentence
            sides = " and ".join(
                f"{self.words.quantity(side)} is {self._number(source)}"
                for side, source in ((a, a_source), (b, b_source))
                if side.get("type") != "number"
            )
            return (
                f"For {self.name}, {sides or 'the comparison'} "
                f"({self.words.quantity(a)} {self.words.compares(op)} {self.words.quantity(b)}: "
                f"{'yes' if result else 'no'})."
            )
        return f"“{_label(node)}” says {'yes' if result else 'no'}."

    def _number(self, source) -> str:
        value = self._value(source)
        if isinstance(value, bool) or not isinstance(value, int | Fraction):
            return "?"
        return decimal_text(Fraction(value))


class Ruling:
    """The rule ``key``, as ``graph``, asked about people in ``election`` (which may be unsaved:
    a region, a kind, a branch and a league are all it needs). The graph is checked once."""

    def __init__(self, key: str, graph, election, book: Book | None = None):
        self.election = election
        self.book = book or Book(election.region)
        self.words = Words.for_election(election)
        title = defaults.BY_KEY[key].title
        broken = defaults.unusable(key, graph)
        self.error = f"The rule “{title}” cannot be worked out: {broken}" if broken else ""
        self.graph = None if broken else model.read(graph)

    def of(self, user) -> Answer:
        if self.graph is None:
            return Answer(False, error=self.error)
        graph = self.graph
        facts = self.book.facts(graph, user.pk, self.election)
        try:
            yes, outputs = evaluate_answer(graph, facts)
        except NodeError as error:
            return Answer(False, error=f"The rule cannot be worked out: {error}")
        final = next(n for n in graph["nodes"] if NODE_TYPES[n["type"]].kind == "final")
        reader = _Reader(graph, outputs, facts, name_of(user), self.words)
        try:
            for source in reader.into.get((final["id"], "answer"), []):
                reader.read(source)
        except RecursionError:  # a graph far deeper than the editor lets one be
            reader.said.clear()
        votes = final["settings"].get("votes")
        return Answer(
            yes,
            reader.said,
            [(_label(n), shown(facts[n["id"]])) for n in graph["nodes"] if n["id"] in facts],
            votes if votes in ("one", "team") else "one",
        )


def ask(key: str, graph, user, election, book: Book | None = None) -> Answer:
    """What the rule ``key``, as ``graph``, says about ``user`` in ``election``."""
    return Ruling(key, graph, election, book).of(user)
