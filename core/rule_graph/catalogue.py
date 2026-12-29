"""Node types, link types, ports and the wiring rules.

A wire carries a ``number`` or a ``yesno``. Whether a value is one number or one per row of a List
is worked out by the check and the evaluator, not by the wire type (see the 2026-12-08 design).
"""

from dataclasses import asdict, dataclass, field, replace
from functools import cache

from django.utils import translation
from django.utils.translation import gettext, ngettext, pgettext_lazy
from django.utils.translation import gettext_lazy as _

from core.rule_graph import model
from core.rule_graph.units import decimal_text, parse_decimal

GROUPS = {  # the headings of the palette, in order
    "input": pgettext_lazy("rule graph", "Input"),
    "numbers": pgettext_lazy("rule graph", "Numbers"),
    "judges": _("Combine judges"),
    "overall": pgettext_lazy("rule graph", "Overall"),
    "choose": _("Compare and choose"),
    "rows": pgettext_lazy("rule graph", "Rows"),
    "final": pgettext_lazy("rule graph", "Final"),
}
JUDGING_SCOPES = ("line", "maze", "simulation")
COMPARE_OPS = ("gt", "gte", "lt", "lte", "eq")
FIELD_KINDS = ("tick", "count", "capped", "number", "choice")


@dataclass(frozen=True)
class LinkType:
    label: str
    word: str  # the same inside a sentence or a list
    color: str


@dataclass(frozen=True)
class Port:
    id: str
    dir: str  # "in" | "out"
    type: str
    label: str
    min: int = 0
    max: int | None = None  # None: unbounded
    shape: str = ""  # "row": one value per row of a List (column outputs of a List)
    fold: str = ""  # a group name: the card hides these ports unless wired or the node is open
    hint: str = ""  # a sentence for the port's tooltip


@dataclass(frozen=True)
class NodeType:
    type: str
    kind: str  # input | calc | final
    label: str
    group: str  # a key of ``GROUPS``
    blurb: str
    color: str
    defaults: dict = field(default_factory=dict)
    ports: object = None  # callable(node) -> list[Port]
    scopes: tuple = JUDGING_SCOPES  # the graph kinds (``graph["league"]``) that may hold this type

    @property
    def name(self) -> str:
        """The English label: the name a new node is stored with, whoever makes it."""
        with translation.override(None):
            return str(self.label)


LINK_TYPES = {  # the order of the legend
    "number": LinkType(
        pgettext_lazy("rule graph", "Number"), pgettext_lazy("rule graph", "number"), "#f26223"
    ),
    "yesno": LinkType(_("Yes / no"), _("yes / no"), "#15803d"),
    # Not port types: a link out of a column carries one value per row.
    "number_rows": LinkType(_("Numbers per row"), _("numbers per row"), "#7c3aed"),
    "yesno_rows": LinkType(_("Yes / no per row"), _("yes / no per row"), "#db2777"),
    "scores": LinkType(_("Judges' scores"), _("judges' scores"), "#a8740a"),
}


_NUMBER, _YESNO = LINK_TYPES["number"].word, LINK_TYPES["yesno"].word


def _in(id, type, label, min=1, max=1):
    return Port(id, "in", type, label, min, max)


def _out(id, type, label):
    return Port(id, "out", type, label, 0, None)


def _setting(node, key):
    settings = node.get("settings")
    return settings.get(key) if isinstance(settings, dict) else None


def list_fields(node) -> list[dict]:
    """The fields of a List node that can make ports: dicts with a text key and a known kind."""
    fields = _setting(node, "fields")
    return [
        f
        for f in (fields if isinstance(fields, list) else [])
        if isinstance(f, dict)
        and isinstance(f.get("key"), str)
        and f["key"]
        and f.get("kind") in FIELD_KINDS
    ]


def _list_ports(node):
    ports, seen = [], set()

    def add(id, type, label):
        if id not in seen:
            seen.add(id)
            ports.append(Port(id, "out", type, label, 0, None, "row"))

    for f in list_fields(node):
        label = f.get("label") if isinstance(f.get("label"), str) and f["label"] else f["key"]
        if f["kind"] == "choice":
            options = f.get("options")
            for o in options if isinstance(options, list) else []:
                if isinstance(o, dict) and isinstance(o.get("key"), str) and o["key"]:
                    shown = (
                        o["label"] if isinstance(o.get("label"), str) and o["label"] else o["key"]
                    )
                    add(f"{f['key']}.{o['key']}", "yesno", f"{label}: {shown}")
        else:
            add(f["key"], "yesno" if f["kind"] == "tick" else "number", label)
    return ports


INPUT_COLOR, NUMBER_COLOR, YESNO_COLOR, ROWS_COLOR = "#2f6fb3", "#f26223", "#15803d", "#a8740a"

NODE_TYPES: dict[str, NodeType] = {}


def _def(type, kind, label, group, blurb, color, defaults, ports, scopes=JUDGING_SCOPES):
    NODE_TYPES[type] = NodeType(type, kind, label, group, blurb, color, defaults, ports, scopes)


def _calc(type, label, group, blurb, color, ports, defaults=None, scopes=JUDGING_SCOPES):
    _def(type, "calc", label, group, blurb, color, defaults or {}, ports, scopes)


# Inputs: output only. A run maps the node id to the judge's value.
_def("tick", "input", _("Tick"), "input", _("A yes/no the judge ticks once per run."), INPUT_COLOR, {},
     lambda n: [_out("value", "yesno", _("yes / no"))])  # fmt: skip
_def("ticks", "input", _("Ticks"), "input",
     _("A list of done / not done ticks; gives how many were ticked."),
     INPUT_COLOR, {},
     lambda n: [_out("ticked", "number", _("ticked"))])  # fmt: skip
_def("count", "input", pgettext_lazy("rule graph", "Count"), "input", _("A whole number, open-ended or with limits."), INPUT_COLOR,
     {"min": 0, "max": None}, lambda n: [_out("count", "number", pgettext_lazy("rule graph", "count"))])  # fmt: skip
_def("capped", "input", _("Capped count"), "input", _('A 0..N picker, e.g. "attempts, up to 3".'),
     INPUT_COLOR, {"max": 3}, lambda n: [_out("count", "number", pgettext_lazy("rule graph", "count"))])  # fmt: skip
_def("list", "input", pgettext_lazy("rule graph", "List"), "input",
     _("Rows with fields (stretches, victims, rescue order…); gives one column per field."),
     INPUT_COLOR, {"fields": []}, _list_ports)  # fmt: skip
_def("time", "input", pgettext_lazy("rule graph", "Time"), "input",
     _("The run time in seconds (tie-break), with an optional limit."), INPUT_COLOR, {"limit": None},
     lambda n: [_out("time", "number", _("seconds"))])  # fmt: skip


def _one(
    type, label, group, blurb, ins, out_id="out", out_type="number", color=NUMBER_COLOR, **defaults
):
    ports = [*ins, _out(out_id, out_type, label)]
    _calc(type, label, group, blurb, color, lambda n: list(ports), defaults)


def _num(id, label=_NUMBER, min=1, max=1):
    return _in(id, "number", label, min, max)


def _yes(id, label=_YESNO, min=1, max=1):
    return _in(id, "yesno", label, min, max)


# Numbers
_one(
    "number",
    pgettext_lazy("rule graph", "Number"),
    "numbers",
    _("A fixed number, e.g. 1.4 (up to 6 decimals)."),
    [],
    "value",
    value="0",
)
_one(
    "add",
    pgettext_lazy("rule graph", "Add"),
    "numbers",
    _("Adds everything wired in."),
    [_num("terms", _("terms"), 1, None)],
)
_one("subtract", _("Subtract"), "numbers", _("a minus b."), [_num("a", "a"), _num("b", "b")])
_one(
    "multiply",
    _("Multiply"),
    "numbers",
    _("Multiplies everything wired in."),
    [_num("factors", _("factors"), 1, None)],
)
_one(
    "divide",
    _("Divide"),
    "numbers",
    _("a divided by b; dividing by 0 gives 0."),
    [_num("a", "a"), _num("b", "b")],
)
_one("power", _("Power"), "numbers",
     _("base to the power of a whole exponent (rounded down, 0 to 1000)."),
     [_num("base", pgettext_lazy("rule graph", "base")), _num("exponent", _("exponent"))])  # fmt: skip
_one(
    "min",
    _("Lowest"),
    "numbers",
    _("The lowest of the values."),
    [_num("values", _("values"), 2, None)],
)
_one(
    "max",
    _("Highest"),
    "numbers",
    _("The highest of the values."),
    [_num("values", _("values"), 2, None)],
)
_one(
    "round",
    pgettext_lazy("rule graph", "Round"),
    "numbers",
    _("Rounds half up, toward the higher whole number."),
    [_num("in", pgettext_lazy("rule graph", "number"))],
)

# Compare and choose
_one("compare", pgettext_lazy("rule graph", "Compare"), "choose", _("Is a greater than, at least, less than, at most or equal to b?"),
     [_num("a", "a"), _num("b", "b")], "result", "yesno", YESNO_COLOR, op="gt")  # fmt: skip
_one("if", pgettext_lazy("rule graph", "If"), "choose", _("The first number when the condition is yes, else the second."),
     [_yes("condition", _("condition")), _num("then", pgettext_lazy("rule graph", "then")), _num("else", pgettext_lazy("rule graph", "else"))])  # fmt: skip
_one("and", pgettext_lazy("rule graph", "And"), "choose", _("Yes when all are yes."),
     [_yes("inputs", _("yes / no"), 1, None)], "result", "yesno", YESNO_COLOR)  # fmt: skip
_one("or", pgettext_lazy("rule graph", "Or"), "choose", _("Yes when any is yes."),
     [_yes("inputs", _("yes / no"), 1, None)], "result", "yesno", YESNO_COLOR)  # fmt: skip
_one("not", pgettext_lazy("rule graph", "Not"), "choose", _("Turns yes into no and no into yes."),
     [_yes("in")], "result", "yesno", YESNO_COLOR)  # fmt: skip

# Rows
_one(
    "sum",
    pgettext_lazy("rule graph", "Sum"),
    "rows",
    _("Adds the numbers of all rows."),
    [_num("in", _("column"))],
    color=ROWS_COLOR,
)
_one(
    "product",
    _("Product"),
    "rows",
    _("Multiplies the numbers of all rows."),
    [_num("in", _("column"))],
    color=ROWS_COLOR,
)
_one(
    "count_yes",
    _("Count yes"),
    "rows",
    _("How many rows say yes."),
    [_yes("in", _("column"))],
    color=ROWS_COLOR,
)
_one("running_count", _("Running count"), "rows",
     _("For each row: how many earlier rows say yes."), [_yes("in", _("column"))], color=ROWS_COLOR)  # fmt: skip
_one("running_sum", _("Running sum"), "rows",
     _("For each row: the sum of the earlier rows."), [_num("in", _("column"))], color=ROWS_COLOR)  # fmt: skip
_one("lookup", _("Look up"), "rows",
     _("Picks the n-th number of a list (the first is 0); too low or too high takes the first or last."),
     [_num("index", pgettext_lazy("rule graph", "index"))], color=ROWS_COLOR, values=["0"])  # fmt: skip

# The final score
_def("final", "final", pgettext_lazy("rule graph", "Final score"), "final", _("The number the run gets. Exactly one per graph."),
     "#2c1a10", {},
     lambda n: [
         _num("score", pgettext_lazy("rule graph", "score")),
         _num("raw", _("raw score shown"), 0, 1),
         _num("time", _("time (tie-break)"), 0, 1),
     ])  # fmt: skip


# Scoring graphs: one per league, scope ``ranking`` ------------------------------------------------
RANKING = "ranking"
SCORING = (RANKING,)
ROW_PER_QUESTION = Port("value", "out", "number", _("per question"), 0, None, "row")

for _t in ("number", "add", "subtract", "multiply", "divide", "min", "max", "round", "sum", "if"):
    NODE_TYPES[_t] = replace(NODE_TYPES[_t], scopes=(*JUDGING_SCOPES, *SCORING))
NODE_TYPES["round"] = replace(NODE_TYPES["round"], defaults={"decimals": 0, "mode": "up"})


def keyed_rows(node, setting) -> list[dict]:
    """The rows of a list setting (``entries``, ``questions``) that can make ports: dicts with a text
    key (no ``.`` or ``/``), the first of each key."""
    rows, seen, out = _setting(node, setting), set(), []
    for e in rows if isinstance(rows, list) else []:
        key = e.get("key") if isinstance(e, dict) else None
        if isinstance(key, str) and key and "." not in key and "/" not in key and key not in seen:
            seen.add(key)
            out.append(e)
    return out


def weighted_entries(node) -> list[dict]:
    return keyed_rows(node, "entries")


def form_questions(node) -> list[dict]:
    return keyed_rows(node, "questions")


def _row_label(row) -> str:
    return row["label"] if isinstance(row.get("label"), str) and row["label"] else row["key"]


def _scoring_input(type, label, blurb, ports, defaults=None):
    _def(type, "input", label, "input", blurb, INPUT_COLOR, defaults or {}, ports, SCORING)


FACTOR_HINT = _(
    "1 when handed in on time, else (100 minus the late penalty %) / 100. The percent is the team's late penalty on this document, set on the document or by the host on the hand-in."
)


def _assessed_ports(node):
    return [
        _out("scores", "scores", _("all questions")),
        _out("max", "number", pgettext_lazy("rule graph", "maximum")),
        Port("factor", "out", "number", _("on-time factor"), 0, None, hint=FACTOR_HINT),
        *(
            Port(f"q.{q['key']}", "out", "scores", _row_label(q), 0, None, fold="questions")
            for q in form_questions(node)
        ),
    ]


_scoring_input("assessed", _("Document or interview"),
               _("A document or an interview and what its judges scored, picked by name."),
               _assessed_ports, {"part": "", "questions": []})  # fmt: skip
_scoring_input("competition", _("Competition"),
               _("A run stage, the Technical Challenge or the gameplay place, picked by name."),
               lambda n: [_out("score", "number", pgettext_lazy("rule graph", "score")), _out("max", "number", pgettext_lazy("rule graph", "maximum"))],
               {"part": ""})  # fmt: skip
_scoring_input("hand", _("Typed-in score"),
               _("A score the organizer types in per team (0 when none is typed)."),
               lambda n: [_out("value", "number", pgettext_lazy("rule graph", "score")), _out("typed", "yesno", _("typed in"))],
               {"key": "", "max": "5"})  # fmt: skip
_scoring_input("allstages", _("All run stages"), _("The average or sum of the score of every run stage."),
               lambda n: [_out("score", "number", pgettext_lazy("rule graph", "score"))], {"combine": "average"})  # fmt: skip


def _judge_ports(node):
    return [_in("scores", "scores", _("judges' scores")), ROW_PER_QUESTION]


_calc("avg", _("Average"), "judges",
      _("Per question the plain average of the judges' scores, at most the question's top."),
      ROWS_COLOR, _judge_ports, scopes=SCORING)  # fmt: skip
_calc("trim", _("Trimmed average"), "judges",
      _("Per question the average without the highest and lowest scores, when enough judges scored."),
      ROWS_COLOR, _judge_ports, {"drop": 1, "from": 5}, SCORING)  # fmt: skip
_calc("median", _("Median"), "judges", _("Per question the middle score of the judges."),
      ROWS_COLOR, _judge_ports, scopes=SCORING)  # fmt: skip
COMBINE_TYPES = ("avg", "trim", "median")

_one("mean", _("Mean"), "numbers", _("The average of the numbers wired in; 0 for none."),
     [_num("terms", _("terms"), 1, None)])  # fmt: skip
NODE_TYPES["mean"] = replace(NODE_TYPES["mean"], scopes=SCORING)
_one("part_score", _("Score on its pages"), "numbers",
     _("Marks a number as the score of the document or interview it follows, as its pages show it."),
     [_num("value", pgettext_lazy("rule graph", "score"))], "score")  # fmt: skip
NODE_TYPES["part_score"] = replace(NODE_TYPES["part_score"], scopes=SCORING)
_calc("normalize", _("Normalize"), "overall",
      _("Scales a value to the maximum or to the best team's value; 0 when that is 0."),
      NUMBER_COLOR,
      lambda n: [
          _num("value", pgettext_lazy("rule graph", "value")),
          _num("maximum", pgettext_lazy("rule graph", "maximum"), 0, 1),
          _out("normalized", "number", _("normalized")),
      ],
      {"mode": "max", "maximum": "100", "to": "100"}, SCORING)  # fmt: skip
_calc("places", _("Places to points"), "overall",
      _("Points for the first places, then the base minus the place; no place gives 0."), NUMBER_COLOR,
      lambda n: [_num("place", pgettext_lazy("rule graph", "place")), _out("points", "number", pgettext_lazy("rule graph", "points"))],
      {"top": "30, 27, 25", "base": "28"}, SCORING)  # fmt: skip


def _weight_text(e) -> str:
    try:
        return decimal_text(parse_decimal(e.get("weight")))
    except ValueError:
        return "?"


def _weighted_ports(node):
    percent = _setting(node, "mode") != "points"
    ports = [
        _in(
            f"in.{e['key']}",
            "number",
            f"{_row_label(e)} \u00b7 {_weight_text(e)} %"
            if percent
            else f"{_row_label(e)} \u00b7 x {_weight_text(e)}",
            0,
            1,
        )
        for e in weighted_entries(node)
    ]
    return [*ports, _out("total", "number", pgettext_lazy("rule graph", "total"))]


_calc("weighted", _("Weighted"), "overall", _("The weighted sum of the parts wired in."), NUMBER_COLOR,
      _weighted_ports, {"mode": "percent", "entries": []}, SCORING)  # fmt: skip
_def("result", "final", pgettext_lazy("rule graph", "Score"), "final", _("The number the team gets. Exactly one per graph."),
     "#2c1a10", {}, lambda n: [_num("score", pgettext_lazy("rule graph", "score"))], SCORING)  # fmt: skip


def ports_of(node: dict) -> list[Port]:
    spec = NODE_TYPES.get(node.get("type"))
    return spec.ports(node) if spec else []


def port_of(node: dict, port_id) -> Port | None:
    return next((p for p in ports_of(node) if p.id == port_id), None)


def drop_vanished_links(graph: dict, node_id) -> int:
    """Remove the links of ``node_id`` whose port the node no longer has (a changed setting changed its
    ports); returns how many."""
    node = model.node(graph, node_id)
    ports = {p.id for p in ports_of(node)} if node else set()

    def vanished(link):
        for side in ("from", "to"):
            end = link.get(side) or {}
            if end.get("node") == node_id and end.get("port") not in ports:
                return True
        return False

    kept = [link for link in graph["links"] if not vanished(link)]
    count = len(graph["links"]) - len(kept)
    graph["links"] = kept
    return count


def _reaches(graph: dict, start, goal) -> bool:
    seen, stack = set(), [start]
    while stack:
        current = stack.pop()
        if current == goal:
            return True
        if current in seen:
            continue
        seen.add(current)
        stack.extend(
            link["to"]["node"]
            for link in model.links_from(graph, current)
            if "node" in (link.get("to") or {})
        )
    return False


def can_connect(graph, from_node, from_port, to_node, to_port) -> tuple[bool, str]:
    """May this output be wired to this input? ``from_node``/``to_node`` are ids."""
    a_node, b_node = model.node(graph, from_node), model.node(graph, to_node)
    a = port_of(a_node, from_port) if a_node else None
    b = port_of(b_node, to_port) if b_node else None
    if not a or not b:
        return False, gettext("That port does not exist.")
    if a.dir != "out" or b.dir != "in":
        return False, gettext("Wire from an output (right) to an input (left).")
    if from_node == to_node:
        return False, gettext("A node cannot feed itself.")
    if a.type != b.type:
        return False, gettext(
            "%(given)s cannot go into a %(wanted)s input. Links connect only matching types."
        ) % {"given": LINK_TYPES[a.type].label, "wanted": LINK_TYPES[b.type].word}
    others = graph["links"]
    if any(
        (link.get("from") or {}) == {"node": from_node, "port": from_port}
        and (link.get("to") or {}) == {"node": to_node, "port": to_port}
        for link in others
    ):
        return False, gettext("Already wired.")
    used = sum(1 for link in others if (link.get("to") or {}) == {"node": to_node, "port": to_port})
    if b.max is not None and used >= b.max:
        return False, ngettext(
            "“%(port)s” takes at most %(count)s link.",
            "“%(port)s” takes at most %(count)s links.",
            b.max,
        ) % {"port": b.label, "count": b.max}
    if _reaches(graph, to_node, from_node):
        return False, gettext("That would make a loop: a node cannot depend on its own result.")
    return True, ""


def _row_kinds(types: dict) -> set[str]:
    """The per-row kinds a graph of these node types can produce: a column comes out of a port that says so
    (a rubric's per-question output) or of a List (any field kind); a node that follows its inputs then
    carries it on, and gives yes / no per row only when a node of these types makes a yes / no from its inputs."""
    sources = {p["type"] for t in types.values() for p in t["ports"] if p.get("shape") == "row"}
    if "list" in types:
        sources |= {"number", "yesno"}
    if not sources:
        return set()
    makes_yesno = any(
        t["kind"] == "calc" and any(p["dir"] == "out" and p["type"] == "yesno" for p in t["ports"])
        for t in types.values()
    )
    return {"number_rows"} | ({"yesno_rows"} if "yesno" in sources or makes_yesno else set())


@cache
def link_kinds(scope=None) -> tuple[str, ...]:
    """The kinds of link (``LINK_TYPES`` keys, legend order) a graph of ``scope`` can produce. The legend
    lists exactly these, and no port shows a kind outside them."""
    types = {
        t.type: {"kind": t.kind, "ports": [asdict(p) for p in t.ports({"settings": t.defaults})]}
        for t in NODE_TYPES.values()
        if scope is None or scope in t.scopes
    }
    wires = {p["type"] for t in types.values() for p in t["ports"]} | _row_kinds(types)
    return tuple(k for k in LINK_TYPES if scope is None or k in wires)


def port_json(port: Port) -> dict:
    """``port`` for the page's script, its lazy texts as plain text."""
    return {**asdict(port), "label": str(port.label), "hint": str(port.hint)}


def describe(scope=None) -> dict:
    """JSON for the palette: the types, groups and link types of ``scope`` (everything when ``None``),
    in the language of the request. ``name`` is the English name a new node is stored with."""
    from core.rule_graph.node_help import (
        help_json,  # it reads the node functions, which read this module
    )

    types = {
        t.type: {
            "label": str(t.label),
            "name": t.name,
            "kind": t.kind,
            "group": t.group,
            "blurb": str(t.blurb),
            "help": help_json(t.type),
            "color": t.color,
            "defaults": t.defaults,
            "ports": [port_json(p) for p in t.ports({"settings": t.defaults})],
        }
        for t in NODE_TYPES.values()
        if scope is None or scope in t.scopes
    }
    return {
        "types": types,
        "groups": [
            {"key": key, "label": str(label)}
            for key, label in GROUPS.items()
            if any(t["group"] == key for t in types.values())
        ],
        "linkTypes": {
            k: {
                "label": str(LINK_TYPES[k].label),
                "word": str(LINK_TYPES[k].word),
                "color": LINK_TYPES[k].color,
            }
            for k in link_kinds(scope)
        },
    }
