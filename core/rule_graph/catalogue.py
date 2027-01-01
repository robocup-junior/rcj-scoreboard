"""Node types, link types, ports and the wiring rules.

A wire carries a ``number`` or a ``yesno``. Whether a value is one number or one per row of a List
is worked out by the check and the evaluator, not by the wire type (see the 2026-12-08 design).
"""

from dataclasses import asdict, dataclass, field, replace
from functools import cache

from core.rule_graph import model
from core.rule_graph.units import decimal_text, parse_decimal

GROUPS = [
    "Input",
    "Facts about a person",
    "Numbers",
    "Combine judges",
    "Overall",
    "Compare and choose",
    "Rows",
    "Final",
]
JUDGING_SCOPES = ("line", "maze", "simulation")
COMPARE_OPS = ("gt", "gte", "lt", "lte", "eq")
FIELD_KINDS = ("tick", "count", "capped", "number", "choice")


@dataclass(frozen=True)
class LinkType:
    label: str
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
    group: str
    blurb: str
    color: str
    defaults: dict = field(default_factory=dict)
    ports: object = None  # callable(node) -> list[Port]
    scopes: tuple = JUDGING_SCOPES  # the graph kinds (``graph["league"]``) that may hold this type


LINK_TYPES = {  # the order of the legend
    "number": LinkType("Number", "#f26223"),
    "yesno": LinkType("Yes / no", "#15803d"),
    # Not port types: a link out of a column carries one value per row.
    "number_rows": LinkType("Numbers per row", "#7c3aed"),
    "yesno_rows": LinkType("Yes / no per row", "#db2777"),
    "scores": LinkType("Judges' scores", "#a8740a"),
}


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
_def("tick", "input", "Tick", "Input", "A yes/no the judge ticks once per run.", INPUT_COLOR, {},
     lambda n: [_out("value", "yesno", "yes / no")])  # fmt: skip
_def("ticks", "input", "Ticks", "Input",
     "A list of done / not done ticks; gives how many were ticked.",
     INPUT_COLOR, {},
     lambda n: [_out("ticked", "number", "ticked")])  # fmt: skip
_def("count", "input", "Count", "Input", "A whole number, open-ended or with limits.", INPUT_COLOR,
     {"min": 0, "max": None}, lambda n: [_out("count", "number", "count")])  # fmt: skip
_def("capped", "input", "Capped count", "Input", 'A 0..N picker, e.g. "attempts, up to 3".',
     INPUT_COLOR, {"max": 3}, lambda n: [_out("count", "number", "count")])  # fmt: skip
_def("list", "input", "List", "Input",
     "Rows with fields (stretches, victims, rescue order…); gives one column per field.",
     INPUT_COLOR, {"fields": []}, _list_ports)  # fmt: skip
_def("time", "input", "Time", "Input",
     "The run time in seconds (tie-break), with an optional limit.", INPUT_COLOR, {"limit": None},
     lambda n: [_out("time", "number", "seconds")])  # fmt: skip


def _one(
    type, label, group, blurb, ins, out_id="out", out_type="number", color=NUMBER_COLOR, **defaults
):
    ports = [*ins, _out(out_id, out_type, label)]
    _calc(type, label, group, blurb, color, lambda n: list(ports), defaults)


def _num(id, label="number", min=1, max=1):
    return _in(id, "number", label, min, max)


def _yes(id, label="yes / no", min=1, max=1):
    return _in(id, "yesno", label, min, max)


# Numbers
_one(
    "number",
    "Number",
    "Numbers",
    "A fixed number, e.g. 1.4 (up to 6 decimals).",
    [],
    "value",
    value="0",
)
_one("add", "Add", "Numbers", "Adds everything wired in.", [_num("terms", "terms", 1, None)])
_one("subtract", "Subtract", "Numbers", "a minus b.", [_num("a", "a"), _num("b", "b")])
_one(
    "multiply",
    "Multiply",
    "Numbers",
    "Multiplies everything wired in.",
    [_num("factors", "factors", 1, None)],
)
_one(
    "divide",
    "Divide",
    "Numbers",
    "a divided by b; dividing by 0 gives 0.",
    [_num("a", "a"), _num("b", "b")],
)
_one("power", "Power", "Numbers",
     "base to the power of a whole exponent (rounded down, 0 to 1000).",
     [_num("base", "base"), _num("exponent", "exponent")])  # fmt: skip
_one("min", "Lowest", "Numbers", "The lowest of the values.", [_num("values", "values", 2, None)])
_one("max", "Highest", "Numbers", "The highest of the values.", [_num("values", "values", 2, None)])
_one(
    "round",
    "Round",
    "Numbers",
    "Rounds half up, toward the higher whole number.",
    [_num("in", "number")],
)

# Compare and choose
_one("compare", "Compare", "Compare and choose", "Is a greater than, at least, less than, at most or equal to b?",
     [_num("a", "a"), _num("b", "b")], "result", "yesno", YESNO_COLOR, op="gt")  # fmt: skip
_one("if", "If", "Compare and choose", "The first number when the condition is yes, else the second.",
     [_yes("condition", "condition"), _num("then", "then"), _num("else", "else")])  # fmt: skip
_one("and", "And", "Compare and choose", "Yes when all are yes.",
     [_yes("inputs", "yes / no", 1, None)], "result", "yesno", YESNO_COLOR)  # fmt: skip
_one("or", "Or", "Compare and choose", "Yes when any is yes.",
     [_yes("inputs", "yes / no", 1, None)], "result", "yesno", YESNO_COLOR)  # fmt: skip
_one("not", "Not", "Compare and choose", "Turns yes into no and no into yes.",
     [_yes("in")], "result", "yesno", YESNO_COLOR)  # fmt: skip

# Rows
_one(
    "sum", "Sum", "Rows", "Adds the numbers of all rows.", [_num("in", "column")], color=ROWS_COLOR
)
_one(
    "product",
    "Product",
    "Rows",
    "Multiplies the numbers of all rows.",
    [_num("in", "column")],
    color=ROWS_COLOR,
)
_one(
    "count_yes",
    "Count yes",
    "Rows",
    "How many rows say yes.",
    [_yes("in", "column")],
    color=ROWS_COLOR,
)
_one("running_count", "Running count", "Rows",
     "For each row: how many earlier rows say yes.", [_yes("in", "column")], color=ROWS_COLOR)  # fmt: skip
_one("running_sum", "Running sum", "Rows",
     "For each row: the sum of the earlier rows.", [_num("in", "column")], color=ROWS_COLOR)  # fmt: skip
_one("lookup", "Look up", "Rows",
     "Picks the n-th number of a list (the first is 0); too low or too high takes the first or last.",
     [_num("index", "index")], color=ROWS_COLOR, values=["0"])  # fmt: skip

# The final score
_def("final", "final", "Final score", "Final", "The number the run gets. Exactly one per graph.",
     "#2c1a10", {},
     lambda n: [
         _num("score", "score"),
         _num("raw", "raw score shown", 0, 1),
         _num("time", "time (tie-break)", 0, 1),
     ])  # fmt: skip


# Scoring graphs: one per league, scope ``ranking`` ------------------------------------------------
RANKING = "ranking"
SCORING = (RANKING,)
ROW_PER_QUESTION = Port("value", "out", "number", "per question", 0, None, "row")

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
    _def(type, "input", label, "Input", blurb, INPUT_COLOR, defaults or {}, ports, SCORING)


FACTOR_HINT = "1 when handed in on time, else (100 minus the late penalty %) / 100. The percent is the team's late penalty on this document, set on the document or by the host on the hand-in."


def _assessed_ports(node):
    return [
        _out("scores", "scores", "all questions"),
        _out("max", "number", "maximum"),
        Port("factor", "out", "number", "on-time factor", 0, None, hint=FACTOR_HINT),
        *(
            Port(f"q.{q['key']}", "out", "scores", _row_label(q), 0, None, fold="questions")
            for q in form_questions(node)
        ),
    ]


_scoring_input("assessed", "Document or interview",
               "A document or an interview and what its judges scored, picked by name.",
               _assessed_ports, {"part": "", "questions": []})  # fmt: skip
_scoring_input("competition", "Competition",
               "A run stage, the Technical Challenge or the gameplay place, picked by name.",
               lambda n: [_out("score", "number", "score"), _out("max", "number", "maximum")],
               {"part": ""})  # fmt: skip
_scoring_input("hand", "Typed-in score",
               "A score the organizer types in per team (0 when none is typed).",
               lambda n: [_out("value", "number", "score"), _out("typed", "yesno", "typed in")],
               {"key": "", "max": "5"})  # fmt: skip
_scoring_input("allstages", "All run stages", "The average or sum of the score of every run stage.",
               lambda n: [_out("score", "number", "score")], {"combine": "average"})  # fmt: skip


def _judge_ports(node):
    return [_in("scores", "scores", "judges' scores"), ROW_PER_QUESTION]


_calc("avg", "Average", "Combine judges",
      "Per question the plain average of the judges' scores, at most the question's top.",
      ROWS_COLOR, _judge_ports, scopes=SCORING)  # fmt: skip
_calc("trim", "Trimmed average", "Combine judges",
      "Per question the average without the highest and lowest scores, when enough judges scored.",
      ROWS_COLOR, _judge_ports, {"drop": 1, "from": 5}, SCORING)  # fmt: skip
_calc("median", "Median", "Combine judges", "Per question the middle score of the judges.",
      ROWS_COLOR, _judge_ports, scopes=SCORING)  # fmt: skip
COMBINE_TYPES = ("avg", "trim", "median")

_one("mean", "Mean", "Numbers", "The average of the numbers wired in; 0 for none.",
     [_num("terms", "terms", 1, None)])  # fmt: skip
NODE_TYPES["mean"] = replace(NODE_TYPES["mean"], scopes=SCORING)
_one("part_score", "Score on its pages", "Numbers",
     "Marks a number as the score of the document or interview it follows, as its pages show it.",
     [_num("value", "score")], "score")  # fmt: skip
NODE_TYPES["part_score"] = replace(NODE_TYPES["part_score"], scopes=SCORING)
_calc("normalize", "Normalize", "Overall",
      "Scales a value to the maximum or to the best team's value; 0 when that is 0.",
      NUMBER_COLOR,
      lambda n: [
          _num("value", "value"),
          _num("maximum", "maximum", 0, 1),
          _out("normalized", "number", "normalized"),
      ],
      {"mode": "max", "maximum": "100", "to": "100"}, SCORING)  # fmt: skip
_calc("places", "Places to points", "Overall",
      "Points for the first places, then the base minus the place; no place gives 0.", NUMBER_COLOR,
      lambda n: [_num("place", "place"), _out("points", "number", "points")],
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
    return [*ports, _out("total", "number", "total")]


_calc("weighted", "Weighted", "Overall", "The weighted sum of the parts wired in.", NUMBER_COLOR,
      _weighted_ports, {"mode": "percent", "entries": []}, SCORING)  # fmt: skip
_def("result", "final", "Score", "Final", "The number the team gets. Exactly one per graph.",
     "#2c1a10", {}, lambda n: [_num("score", "score")], SCORING)  # fmt: skip


# Election rules: scopes ``election-stand`` and ``election-vote`` --------------------------------
# The inputs are facts about one person in one election. The app that knows the people works each
# fact out (``regional.rules.facts``) and hands it in as the node's run value.
ELECTION = model.ELECTION_SCOPES
FACTS = "Facts about a person"
#: The values of a seat box's settings. ``election`` stands for the branch or the league of the
#: election the rule is asked about; a league may also be the key of one league.
SEAT_ROLES = ("any", "chair", "league_rep", "member")
SEAT_BRANCHES = ("election", "any", "junior", "major")
OF_ELECTION, ANY = "election", "any"
SEAT_DEFAULTS = {"role": ANY, "branch": OF_ELECTION, "league": ANY}
SLOT_POSITIONS = ("trustee", "executive", "committee")
#: How many votes a person with a vote has: one, or one for each confirmed team they mentor.
VOTE_UNITS = ("one", "team")
SLOT_MANAGER_NOTE = (
    "The scoreboard cannot read the slot manager yet, so this box says no for everybody."
)

for _t in ("number", "compare", "and", "or", "not"):
    NODE_TYPES[_t] = replace(NODE_TYPES[_t], scopes=(*NODE_TYPES[_t].scopes, *ELECTION))


def _fact(type, label, blurb, ports, defaults=None):
    _def(type, "input", label, FACTS, blurb, INPUT_COLOR, defaults or {}, ports, ELECTION)


_fact("seat_now", "Holds a seat now", "Whether the person sits on the board today, in the seat you pick.",
      lambda n: [_out("holds", "yesno", "holds it")], dict(SEAT_DEFAULTS))  # fmt: skip
_fact("seat_terms", "Terms in a seat, in a row",
      "How many terms the person has served in the seat you pick, one after the other.",
      lambda n: [_out("terms", "number", "terms")], {**SEAT_DEFAULTS, "break_years": 1})  # fmt: skip
_fact("seat_years", "Years since a seat ended",
      "The whole years since the person's last term in the seat you pick ended.",
      lambda n: [_out("years", "number", "years"), _out("ever", "yesno", "held it before")],
      dict(SEAT_DEFAULTS))  # fmt: skip
_fact("region_part", "Has a part in the region",
      "Whether the person is a founder, an institution admin, the mentor of a team or a board member there.",
      lambda n: [_out("has", "yesno", "has a part")])  # fmt: skip
_fact("team_mentor", "Is the mentor of a confirmed team",
      "Whether the person mentors a team that its institution has confirmed, of a confirmed institution.",
      lambda n: [_out("is", "yesno", "is a mentor")], {"league": OF_ELECTION})  # fmt: skip
_fact("institution_admin", "Acts for a confirmed institution",
      "Whether the person is an admin of an institution of the region that a site admin has confirmed.",
      lambda n: [_out("acts", "yesno", "acts for one")])  # fmt: skip
_fact("slot_position", "Holds a position in the slot manager",
      "A trustee, executive or committee member. " + SLOT_MANAGER_NOTE,
      lambda n: [_out("holds", "yesno", "holds it")], {"position": "trustee"})  # fmt: skip
_def("may_stand", "final", "May stand", "Final",
     "Whether the person may stand as a candidate. Exactly one per graph.", YESNO_COLOR, {},
     lambda n: [_yes("answer", "yes / no")], (model.STAND,))  # fmt: skip
_def("has_vote", "final", "Has a vote", "Final",
     "Whether the person votes, and how many votes they have. Exactly one per graph.", YESNO_COLOR,
     {"votes": "one"}, lambda n: [_yes("answer", "yes / no")], (model.VOTE,))  # fmt: skip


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
        return False, "That port does not exist."
    if a.dir != "out" or b.dir != "in":
        return False, "Wire from an output (right) to an input (left)."
    if from_node == to_node:
        return False, "A node cannot feed itself."
    if a.type != b.type:
        return False, (
            f"{LINK_TYPES[a.type].label} cannot go into a {LINK_TYPES[b.type].label.lower()} input. "
            "Links connect only matching types."
        )
    others = graph["links"]
    if any(
        (link.get("from") or {}) == {"node": from_node, "port": from_port}
        and (link.get("to") or {}) == {"node": to_node, "port": to_port}
        for link in others
    ):
        return False, "Already wired."
    used = sum(1 for link in others if (link.get("to") or {}) == {"node": to_node, "port": to_port})
    if b.max is not None and used >= b.max:
        return False, f"“{b.label}” takes at most {b.max} link{'' if b.max == 1 else 's'}."
    if _reaches(graph, to_node, from_node):
        return False, "That would make a loop: a node cannot depend on its own result."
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


def describe(scope=None) -> dict:
    """JSON for the palette: the types, groups and link types of ``scope`` (everything when ``None``)."""
    from core.rule_graph.node_help import (
        help_json,  # it reads the node functions, which read this module
    )

    types = {
        t.type: {
            "label": t.label,
            "kind": t.kind,
            "group": t.group,
            "blurb": t.blurb,
            "help": help_json(t.type),
            "color": t.color,
            "defaults": t.defaults,
            "ports": [asdict(p) for p in t.ports({"settings": t.defaults})],
        }
        for t in NODE_TYPES.values()
        if scope is None or scope in t.scopes
    }
    return {
        "types": types,
        "groups": [g for g in GROUPS if any(t["group"] == g for t in types.values())],
        "linkTypes": {
            k: {"label": LINK_TYPES[k].label, "color": LINK_TYPES[k].color}
            for k in link_kinds(scope)
        },
    }
