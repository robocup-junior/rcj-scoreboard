"""What each kind of node is and does, in plain words, with a small worked example for those that
work on tables of numbers: the one source of the editor's info boxes (``catalogue.describe`` hands
``help_json`` to the palette and the node pop-up).

An ``Example`` holds the node's settings, the rows it is fed and the output it gives for them.
``run_example`` works the same rows out with the real node code (``evaluate.apply_node``), so a test
can check that the numbers shown are the numbers the node gives. The texts are lazy; ``help_json``
turns them into plain text when they are sent.
"""

from dataclasses import dataclass, field
from fractions import Fraction as F

from django.utils.translation import gettext, pgettext_lazy
from django.utils.translation import gettext_lazy as _

from core.rule_graph.nodes import Column, best_of
from core.rule_graph.units import decimal_text


@dataclass(frozen=True)
class Row:
    label: str
    #: What is wired into each input port: one value, or a list for a port with several wires.
    ins: dict = field(default_factory=dict)
    #: What the judge or the organizer recorded, for the nodes that read it.
    run: object = None
    #: The value the node gives for this row (``None`` in a table that gives one total).
    out: object = None


@dataclass(frozen=True)
class Example:
    steps: str  # one or two sentences: what happens to the table
    rows: tuple
    out: str  # the output port shown
    #: ``((port id or "run", heading), ...)``: the input columns shown.
    cols: tuple
    out_head: str
    settings: dict = field(default_factory=dict)
    row_head: str = _("Team")
    #: Empty: every row goes through the node on its own. ``{port: "list" | "column"}``: all rows
    #: together are the value of that port ("run": the recorded value), and the node is run once.
    together: dict = field(default_factory=dict)
    #: The one number a node over all rows gives (``Row.out`` is then not used).
    total: object = None
    total_label: str = ""


@dataclass(frozen=True)
class NodeHelp:
    what: str
    inputs: str
    output: str
    examples: tuple = ()


# ---- running an example with the real node code -------------------------------------------------


def _wires(value) -> list:
    return list(value) if isinstance(value, list) else [value]


def _number(value):
    return F(value) if isinstance(value, int) and not isinstance(value, bool) else value


def run_example(type: str, ex: Example):
    """``(outputs per row, total)`` from the real node: for a table node ``outputs`` is the output
    column (else ``None``) and ``total`` its single number (else ``None``)."""
    from core.rule_graph.evaluate import apply_node

    node = {"id": "n", "type": type, "settings": ex.settings, "label": ""}
    if ex.together:
        ins = {}
        for port, how in ex.together.items():
            if port != "run":
                values = [_number(r.ins[port]) for r in ex.rows]
                ins[port] = [Column("rows", values) if how == "column" else values]
        run = [r.run for r in ex.rows] if "run" in ex.together else None
        out = apply_node(node, ins, run, False)[ex.out]
        return (list(out.values), None) if isinstance(out, Column) else (None, out)
    ins_by_row = [
        {p: [_number(v) for v in _wires(value)] for p, value in r.ins.items()} for r in ex.rows
    ]
    best = best_of(ins_by_row) if type == "normalize" else None
    outs = [
        apply_node(node, ins, best if type == "normalize" else row.run, False)[ex.out]
        for row, ins in zip(ex.rows, ins_by_row, strict=True)
    ]
    return outs, None


# ---- showing values -------------------------------------------------------------------------------


def show(value) -> str:
    """A table cell: numbers without trailing zeros, yes / no, a dash for nothing."""
    if value is None:
        return "\u2013"
    if isinstance(value, bool):
        return gettext("yes") if value else gettext("no")
    if isinstance(value, int | F):
        return decimal_text(F(value))
    if isinstance(value, list):
        if value and all(isinstance(v, dict) and "done" in v for v in value):
            return " ".join("\u2713" if v["done"] else "\u2717" for v in value)
        return ", ".join(show(v) for v in value)
    if isinstance(value, dict):
        if "ratings" in value:
            return show(value["ratings"])
        if "score" in value:
            return gettext("%(score)s of %(maximum)s") % {
                "score": show(value["score"]),
                "maximum": show(value["max"]),
            }
        return ", ".join(f"{k} {show(v)}" for k, v in value.items())
    return str(value)


def _example_json(ex: Example) -> dict:
    head = [str(h) for h in (ex.row_head, *(h for _key, h in ex.cols), ex.out_head)]
    rows = [
        [
            str(r.label),
            *(show(r.run if key == "run" else r.ins.get(key)) for key, _head in ex.cols),
            "" if ex.total_label else show(r.out),
        ]
        for r in ex.rows
    ]
    if ex.total_label:
        rows.append([str(ex.total_label), *([""] * len(ex.cols)), show(ex.total)])
    return {"steps": str(ex.steps), "head": head, "rows": rows, "total": bool(ex.total_label)}


def help_json(type: str) -> dict | None:
    h = HELP.get(type)
    if h is None:
        return None
    return {
        "what": str(h.what),
        "inputs": str(h.inputs),
        "output": str(h.output),
        "examples": [_example_json(e) for e in h.examples],
    }


# ---- the texts ------------------------------------------------------------------------------------

HELP: dict[str, NodeHelp] = {}


def _h(type, what, inputs, output, *examples):
    HELP[type] = NodeHelp(what, inputs, output, examples)


# Inputs of a rule set (a judge fills them in for each run) -----------------------------------------

_h("tick", _("A yes / no the judge ticks once per run, such as \"reached the end\"."),
   _("Nothing is wired in: the judge's tick is the input."),
   _("Yes when ticked, else no."))  # fmt: skip
_h("ticks", _("A list of tasks the judge marks done or not done."),
   _("Nothing is wired in: the judge marks each task."),
   _("How many tasks were marked done."),
   Example(_("Each run's tasks are counted: a task marked done counts one."),
           (Row(_("Run 1"), run=[{"done": True}, {"done": True}, {"done": False}], out=2),
            Row(_("Run 2"), run=[{"done": False}, {"done": False}, {"done": False}], out=0),
            Row(_("Run 3"), run=[{"done": True}, {"done": True}, {"done": True}], out=3)),
           "ticked", (("run", _("Tasks")),), _("Ticked"), row_head=_("Run")))  # fmt: skip
_h("count", _("A whole number the judge enters, such as the number of obstacles passed. It can have a lowest and a highest value."),
   _("Nothing is wired in: the judge enters the number."),
   _("The number, held between the lowest and highest value."),
   Example(_("A number below the lowest value (0) becomes 0, one above the highest (5) becomes 5."),
           (Row(_("Run 1"), run=3, out=3), Row(_("Run 2"), run=9, out=5), Row(_("Run 3"), run=-2, out=0)),
           "count", (("run", pgettext_lazy("rule graph", "Entered")),), pgettext_lazy("rule graph", "Count"), {"min": 0, "max": 5}, row_head=_("Run")))  # fmt: skip
_h("capped", _("A pick from 0 up to a limit, such as \"attempts, up to 3\"."),
   _("Nothing is wired in: the judge picks the number."),
   _("The number picked, never above the limit."),
   Example(_("The limit is 3: a higher entry counts as 3."),
           (Row(_("Run 1"), run=2, out=2), Row(_("Run 2"), run=7, out=3)),
           "count", (("run", pgettext_lazy("rule graph", "Entered")),), pgettext_lazy("rule graph", "Count"), {"max": 3}, row_head=_("Run")))  # fmt: skip
_h("list", _("A table of rows the judge fills in, such as the stretches of a track or the victims found. Every field of a row gets its own output."),
   _("Nothing is wired in: the judge adds the rows."),
   _("One column per field, with one value for each row. Wire a column into Sum, Count yes, Running sum and the like to turn it into a number."),
   Example(_("One field, \"Points\", can be 0 to 3. The judge entered three rows; the column holds each row's points, never above 3."),
           (Row(_("Row 1"), run={"points": 2}, out=2), Row(_("Row 2"), run={"points": 5}, out=3),
            Row(_("Row 3"), run={"points": 0}, out=0)),
           "points", (("run", pgettext_lazy("rule graph", "Entered")),), _("Points column"),
           {"fields": [{"key": "points", "label": "Points", "kind": "capped", "max": 3}]},  # not translated
           row_head=_("Row"), together={"run": "list"}))  # fmt: skip
_h("time", _("The run time in seconds, used to break ties. It can have a limit."),
   _("Nothing is wired in: the time is recorded for the run."),
   _("The time in seconds, never above the limit."),
   Example(_("The limit is 300 seconds: a longer run counts as 300."),
           (Row(_("Run 1"), run=95, out=95), Row(_("Run 2"), run=400, out=300)),
           "time", (("run", pgettext_lazy("rule graph", "Recorded")),), _("Seconds"), {"limit": 300}, row_head=_("Run")))  # fmt: skip

# Numbers ------------------------------------------------------------------------------------------

_h("number", _("A fixed number you type, up to 6 decimals, such as 1.4."),
   _("Nothing is wired in."), _("The number."))  # fmt: skip
_h("add", _("Adds everything wired in."), _("Any number of numbers."), _("Their sum."),
   Example(_("Each team's numbers are added."),
           (Row(_("Team A"), {"terms": [2, 3, 4]}, out=9), Row(_("Team B"), {"terms": [5, F("0.5")]}, out=F("5.5"))),
           "out", (("terms", pgettext_lazy("rule graph", "Numbers")),), pgettext_lazy("rule graph", "Sum")))  # fmt: skip
_h("subtract", _("Takes b away from a."), _("Two numbers: a and b."), _("a minus b."),
   Example(_("b is taken away from a."),
           (Row(_("Team A"), {"a": 10, "b": 4}, out=6), Row(_("Team B"), {"a": 3, "b": 5}, out=-2)),
           "out", (("a", "a"), ("b", "b")), _("a \u2212 b")))  # fmt: skip
_h("multiply", _("Multiplies everything wired in."), _("Any number of numbers."), _("Their product."),
   Example(_("The numbers are multiplied; a factor of 0.5 halves the result."),
           (Row(_("Team A"), {"factors": [8, F("0.5")]}, out=4), Row(_("Team B"), {"factors": [3, 2, 2]}, out=12)),
           "out", (("factors", pgettext_lazy("rule graph", "Numbers")),), _("Product")))  # fmt: skip
_h("divide", _("Divides a by b. Dividing by 0 gives 0."), _("Two numbers: a and b."), _("a divided by b."),
   Example(_("a is divided by b; a b of 0 gives 0 instead of an error."),
           (Row(_("Team A"), {"a": 9, "b": 4}, out=F("2.25")), Row(_("Team B"), {"a": 5, "b": 0}, out=0)),
           "out", (("a", "a"), ("b", "b")), _("a \u00f7 b")))  # fmt: skip
_h("power", _("Raises the base to a whole exponent (the exponent is rounded down, from 0 to 1000)."),
   _("Two numbers: the base and the exponent."), _("The base to the power of the exponent."),
   Example(_("2 to the power of 3 is 2 \u00d7 2 \u00d7 2."),
           (Row(_("Team A"), {"base": 2, "exponent": 3}, out=8), Row(_("Team B"), {"base": 5, "exponent": 0}, out=1)),
           "out", (("base", pgettext_lazy("rule graph", "Base")), ("exponent", _("Exponent"))), _("Power")))  # fmt: skip
_h("min", _("Takes the lowest of the numbers wired in."), _("Two or more numbers."), _("The lowest."),
   Example(_("The lowest of each team's numbers."),
           (Row(_("Team A"), {"values": [7, 4, 9]}, out=4), Row(_("Team B"), {"values": [10, 10]}, out=10)),
           "out", (("values", pgettext_lazy("rule graph", "Numbers")),), _("Lowest")))  # fmt: skip
_h("max", _("Takes the highest of the numbers wired in."), _("Two or more numbers."), _("The highest."),
   Example(_("The highest of each team's numbers."),
           (Row(_("Team A"), {"values": [7, 4, 9]}, out=9), Row(_("Team B"), {"values": [10, 10]}, out=10)),
           "out", (("values", pgettext_lazy("rule graph", "Numbers")),), _("Highest")))  # fmt: skip
_h("round", _("Rounds a number to a number of decimals. \"Half up\" rounds 2.5 to 3; \"to the even number\" rounds 2.5 to 2 and 3.5 to 4."),
   _("One number."), _("The rounded number."),
   Example(_("Rounded to 0 decimals, half up."),
           (Row(_("Team A"), {"in": F("2.5")}, out=3), Row(_("Team B"), {"in": F("7.4")}, out=7), Row(_("Team C"), {"in": F("-2.5")}, out=-2)),
           "out", (("in", pgettext_lazy("rule graph", "Number")),), _("Rounded"), {"decimals": 0, "mode": "up"}))  # fmt: skip

# Compare and choose -------------------------------------------------------------------------------

_h("compare", _("Checks how a compares with b: greater than, at least, less than, at most or equal."),
   _("Two numbers: a and b."), _("Yes or no."),
   Example(_("Set to \"a is at least b\"."),
           (Row(_("Team A"), {"a": 5, "b": 5}, out=True), Row(_("Team B"), {"a": 3, "b": 5}, out=False)),
           "result", (("a", "a"), ("b", "b")), _("Yes / no"), {"op": "gte"}))  # fmt: skip
_h("if", _("Picks one of two numbers by a yes / no."),
   _("A yes / no (the condition) and two numbers: then and else."),
   _("\"Then\" when the condition is yes, else \"else\"."),
   Example(_("The condition picks which number goes on."),
           (Row(_("Team A"), {"condition": True, "then": 10, "else": 2}, out=10),
            Row(_("Team B"), {"condition": False, "then": 10, "else": 2}, out=2)),
           "out", (("condition", _("Condition")), ("then", pgettext_lazy("rule graph", "Then")), ("else", pgettext_lazy("rule graph", "Else"))), pgettext_lazy("rule graph", "Result")))  # fmt: skip
_h("and", _("Says yes only when every yes / no wired in is yes."), _("One or more yes / no."), _("Yes or no."),
   Example(_("One \"no\" is enough for no."),
           (Row(_("Team A"), {"inputs": [True, True]}, out=True), Row(_("Team B"), {"inputs": [True, False]}, out=False)),
           "result", (("inputs", _("Inputs")),), _("Yes / no")))  # fmt: skip
_h("or", _("Says yes when any yes / no wired in is yes."), _("One or more yes / no."), _("Yes or no."),
   Example(_("One \"yes\" is enough for yes."),
           (Row(_("Team A"), {"inputs": [False, True]}, out=True), Row(_("Team B"), {"inputs": [False, False]}, out=False)),
           "result", (("inputs", _("Inputs")),), _("Yes / no")))  # fmt: skip
_h("not", _("Turns yes into no and no into yes."), _("One yes / no."), _("The opposite."))  # fmt: skip

# Rows (tables of one number per row) ---------------------------------------------------------------

_h("sum", _("Adds up the numbers of a column."), _("A column from a List."), _("One number: the total."),
   Example(_("The column's numbers are added."),
           (Row(_("Row 1"), {"in": 2}), Row(_("Row 2"), {"in": 5}), Row(_("Row 3"), {"in": 1})),
           "out", (("in", _("Column")),), pgettext_lazy("rule graph", "Result"), row_head=_("Row"), together={"in": "column"},
           total=8, total_label=pgettext_lazy("rule graph", "Sum")))  # fmt: skip
_h("product", _("Multiplies the numbers of a column."), _("A column from a List."), _("One number: the product."),
   Example(_("The column's numbers are multiplied."),
           (Row(_("Row 1"), {"in": 2}), Row(_("Row 2"), {"in": 3}), Row(_("Row 3"), {"in": 4})),
           "out", (("in", _("Column")),), pgettext_lazy("rule graph", "Result"), row_head=_("Row"), together={"in": "column"},
           total=24, total_label=_("Product")))  # fmt: skip
_h("count_yes", _("Counts the rows of a column that say yes."), _("A yes / no column from a List."), _("One number: how many rows say yes."),
   Example(_("Two of the three rows say yes."),
           (Row(_("Row 1"), {"in": True}), Row(_("Row 2"), {"in": False}), Row(_("Row 3"), {"in": True})),
           "out", (("in", _("Column")),), pgettext_lazy("rule graph", "Result"), row_head=_("Row"), together={"in": "column"},
           total=2, total_label=_("Yes rows")))  # fmt: skip
_h("running_count", _("For each row: how many rows before it say yes. Good for \"the second checkpoint counts more\"."),
   _("A yes / no column from a List."), _("A column: one number per row."),
   Example(_("Each row shows the yes rows above it, not itself."),
           (Row(_("Row 1"), {"in": True}, out=0), Row(_("Row 2"), {"in": True}, out=1),
            Row(_("Row 3"), {"in": False}, out=2), Row(_("Row 4"), {"in": True}, out=2)),
           "out", (("in", _("Yes / no")),), _("Yes rows before"), row_head=_("Row"), together={"in": "column"}))  # fmt: skip
_h("running_sum", _("For each row: the sum of the rows before it."), _("A column from a List."), _("A column: one number per row."),
   Example(_("Each row shows the total of the rows above it, not itself."),
           (Row(_("Row 1"), {"in": 3}, out=0), Row(_("Row 2"), {"in": 2}, out=3), Row(_("Row 3"), {"in": 4}, out=5)),
           "out", (("in", pgettext_lazy("rule graph", "Number")),), _("Sum before"), row_head=_("Row"), together={"in": "column"}))  # fmt: skip
_h("lookup", _("Picks a number from a table you type. The first entry is number 0; a number too low takes the first entry and too high the last."),
   _("One number: which entry."), _("The entry at that place."),
   Example(_("The table is 0, 3, 5, 10."),
           (Row(_("Team A"), {"index": 1}, out=3), Row(_("Team B"), {"index": 2}, out=5),
            Row(_("Team C"), {"index": 9}, out=10), Row(_("Team D"), {"index": -1}, out=0)),
           "out", (("index", _("Entry number")),), _("Picked"), {"values": ["0", "3", "5", "10"]}))  # fmt: skip
_h("final", _("The number the run gets. Every rule set has exactly one."),
   _("The score, and optionally the raw score shown and the time (tie-break)."),
   _("Nothing: it is the end of the graph."))  # fmt: skip

# Scoring graphs -----------------------------------------------------------------------------------

_h("assessed", _("A document or an interview and what its judges scored for it. Its questions come from the rubric of the one you pick."),
   _("Nothing is wired in: the judges' ratings and the team's late penalty are the input."),
   _("All questions together, the maximum points, the on-time factor ((100 \u2212 late penalty %) / 100, 1 when on time) and one output per question."))  # fmt: skip
_h("competition", _("A run stage, the Technical Challenge or the gameplay place of the league."),
   _("Nothing is wired in: the stage's result is the input."),
   _("The team's score in it and the maximum."))  # fmt: skip
_h("hand", _("A score an organizer types in for each team, such as sportsmanship. Nothing can be wired into it. To use another number for a team with none typed, wire its two outputs into an If."),
   _("Nothing: it is an input."),
   _("The score typed in (0 when none), and yes / no whether one was typed in."),
   Example(_("Team A got a score typed in; for Team B nothing was typed, so its score is 0."),
           (Row(_("Team A"), run=4, out=4), Row(_("Team B"), run=None, out=0)),
           "value", (("run", _("Typed in")),), pgettext_lazy("rule graph", "Score")),
   Example(_("The second output says whether a score was typed in: it can pick between the typed-in score and a computed one in an If."),
           (Row(_("Team A"), run=4, out=True), Row(_("Team B"), run=None, out=False)),
           "typed", (("run", _("Typed in")),), _("Typed in")))  # fmt: skip
_h("allstages", _("The average or the sum of the scores of all run stages of the league (not the Technical Challenge)."),
   _("Nothing is wired in."), _("The average (or sum) of the stages."))  # fmt: skip

_h("avg", _("Combines what several judges gave for each question: the plain average, never above the question's maximum."),
   _("The judges' ratings from a Document or interview."), _("A column: one number per question."),
   Example(_("Each question's ratings are averaged."),
           (Row(_("Design"), {"scores": {"key": "d", "ratings": [8, 9, 7], "top": 10}}, out=8),
            Row(_("Code"), {"scores": {"key": "c", "ratings": [5, 6, 10], "top": 10}}, out=7),
            Row(_("Teamwork"), {"scores": {"key": "t", "ratings": [4, 5], "top": 10}}, out=F("4.5"))),
           "value", (("scores", _("Judges' ratings")),), _("Average"), row_head=_("Question"), together={"scores": "list"}))  # fmt: skip
_h("trim", _("Combines what several judges gave for each question, without the highest and lowest ratings when enough judges rated: it takes out one extreme at each end, so a single odd judge counts less. With fewer judges than the \"from\" number, it is the plain average."),
   _("The judges' ratings from a Document or interview."), _("A column: one number per question."),
   Example(_("Drop 1 at each end, from 5 judges. Design has 5 judges: the 3 and the 10 are dropped. Code has 5: the 5 and the 9. Teamwork has only 3, so all count."),
           (Row(_("Design"), {"scores": {"key": "d", "ratings": [9, 9, 10, 3, 9], "top": 10}}, out=9),
            Row(_("Code"), {"scores": {"key": "c", "ratings": [5, 6, 7, 8, 9], "top": 10}}, out=7),
            Row(_("Teamwork"), {"scores": {"key": "t", "ratings": [4, 6, 5], "top": 10}}, out=5)),
           "value", (("scores", _("Judges' ratings")),), _("Trimmed average"), {"drop": 1, "from": 5},
           row_head=_("Question"), together={"scores": "list"}))  # fmt: skip
_h("median", _("Combines what several judges gave for each question: the middle rating. With an even number of ratings, the average of the two in the middle."),
   _("The judges' ratings from a Document or interview."), _("A column: one number per question."),
   Example(_("Ratings are put in order and the middle one is taken."),
           (Row(_("Design"), {"scores": {"key": "d", "ratings": [7, 8, 9], "top": 10}}, out=8),
            Row(_("Code"), {"scores": {"key": "c", "ratings": [4, 6, 10, 2], "top": 10}}, out=5),
            Row(_("Teamwork"), {"scores": {"key": "t", "ratings": [3], "top": 10}}, out=3)),
           "value", (("scores", _("Judges' ratings")),), _("Median"), row_head=_("Question"), together={"scores": "list"}))  # fmt: skip
_h("mean", _("The average of the numbers wired in; 0 when none. Wire the percentages of several documents in to give them equal weight."),
   _("One or more numbers."), _("Their average."),
   Example(_("Three documents' percentages for Team A, two for Team B (the third was not handed in and is not wired)."),
           (Row(_("Team A"), {"terms": [80, 60, 100]}, out=80), Row(_("Team B"), {"terms": [50, 70]}, out=60)),
           "out", (("terms", _("Documents %")),), _("Mean")))  # fmt: skip
_h("part_score", _("Marks a number as the score of the document or interview it follows, so its pages show this number."),
   _("One number."), _("The same number."))  # fmt: skip
_h("normalize", _("Scales a value so that teams can be compared and added: to a maximum (the value divided by the maximum, times the number to scale to), or to the best team's value, or not at all."),
   _("The value, and optionally a maximum (else the one in the settings)."),
   _("The scaled value. 0 when the maximum, or the best team's value, is 0."),
   Example(_("\"To the best team\", scaled to 100: the best team gets 100, the others in proportion."),
           (Row(_("Team A"), {"value": 40}, out=100), Row(_("Team B"), {"value": 30}, out=75),
            Row(_("Team C"), {"value": 20}, out=50)),
           "normalized", (("value", pgettext_lazy("rule graph", "Value")),), _("Scaled"), {"mode": "best", "to": "100"}),
   Example(_("\"To the maximum\" (20), scaled to 100: the value divided by 20, times 100."),
           (Row(_("Team A"), {"value": 15}, out=75), Row(_("Team B"), {"value": 20}, out=100),
            Row(_("Team C"), {"value": 5}, out=25)),
           "normalized", (("value", pgettext_lazy("rule graph", "Value")),), _("Scaled"), {"mode": "max", "maximum": "20", "to": "100"}))  # fmt: skip
_h("places", _("Turns a place into points: the first places get the points you list, every later place the base minus the place, never below 0. No place gives 0."),
   _("One number: the place (1 is the best)."), _("The points."),
   Example(_("The list is 30, 27, 25 and the base is 28: place 4 gets 28 \u2212 4, place 40 gets 0."),
           (Row(_("Team A"), {"place": 1}, out=30), Row(_("Team B"), {"place": 3}, out=25),
            Row(_("Team C"), {"place": 4}, out=24), Row(_("Team D"), {"place": 40}, out=0)),
           "points", (("place", pgettext_lazy("rule graph", "Place")),), pgettext_lazy("rule graph", "Points"), {"top": "30, 27, 25", "base": "28"}))  # fmt: skip
_h("weighted", _("Adds the parts of the ranking, each times its weight. In \"percent\" the weights are shares of 100; in \"points\" they are plain factors."),
   _("One number for each part you listed in the settings."), _("The weighted total."),
   Example(_("Documents weigh 20 %, the run 80 %: each part is multiplied by its share and the results are added."),
           (Row(_("Team A"), {"in.docs": 50, "in.run": 100}, out=90),
            Row(_("Team B"), {"in.docs": 100, "in.run": 50}, out=60)),
           "total", (("in.docs", _("Documents (20 %)")), ("in.run", _("Run (80 %)"))), pgettext_lazy("rule graph", "Total"),
           {"mode": "percent", "entries": [{"key": "docs", "label": "Documents", "weight": "20"},  # not translated
                                            {"key": "run", "label": "Run", "weight": "80"}]}))  # fmt: skip  # not translated
_h("result", _("The score the team gets. Every scoring graph has exactly one."), _("One number: the score."),
   _("Nothing: it is the end of the graph."))  # fmt: skip
