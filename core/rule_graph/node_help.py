"""What each kind of node is and does, in plain words, with a small worked example for those that
work on tables of numbers: the one source of the editor's info boxes (``catalogue.describe`` hands
``help_json`` to the palette and the node pop-up).

An ``Example`` holds the node's settings, the rows it is fed and the output it gives for them.
``run_example`` works the same rows out with the real node code (``evaluate.apply_node``), so a test
can check that the numbers shown are the numbers the node gives.
"""

from dataclasses import dataclass, field
from fractions import Fraction as F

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
    row_head: str = "Team"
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
        return "yes" if value else "no"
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
            return f"{show(value['score'])} of {show(value['max'])}"
        return ", ".join(f"{k} {show(v)}" for k, v in value.items())
    return str(value)


def _example_json(ex: Example) -> dict:
    head = [ex.row_head, *(h for _key, h in ex.cols), ex.out_head]
    rows = [
        [
            r.label,
            *(show(r.run if key == "run" else r.ins.get(key)) for key, _h in ex.cols),
            "" if ex.total_label else show(r.out),
        ]
        for r in ex.rows
    ]
    if ex.total_label:
        rows.append([ex.total_label, *([""] * len(ex.cols)), show(ex.total)])
    return {"steps": ex.steps, "head": head, "rows": rows, "total": bool(ex.total_label)}


def help_json(type: str) -> dict | None:
    h = HELP.get(type)
    if h is None:
        return None
    return {
        "what": h.what,
        "inputs": h.inputs,
        "output": h.output,
        "examples": [_example_json(e) for e in h.examples],
    }


# ---- the texts ------------------------------------------------------------------------------------

HELP: dict[str, NodeHelp] = {}


def _h(type, what, inputs, output, *examples):
    HELP[type] = NodeHelp(what, inputs, output, examples)


# Inputs of a rule set (a judge fills them in for each run) -----------------------------------------

_h("tick", "A yes / no the judge ticks once per run, such as \"reached the end\".",
   "Nothing is wired in: the judge's tick is the input.",
   "Yes when ticked, else no.")  # fmt: skip
_h("ticks", "A list of tasks the judge marks done or not done.",
   "Nothing is wired in: the judge marks each task.",
   "How many tasks were marked done.",
   Example("Each run's tasks are counted: a task marked done counts one.",
           (Row("Run 1", run=[{"done": True}, {"done": True}, {"done": False}], out=2),
            Row("Run 2", run=[{"done": False}, {"done": False}, {"done": False}], out=0),
            Row("Run 3", run=[{"done": True}, {"done": True}, {"done": True}], out=3)),
           "ticked", (("run", "Tasks"),), "Ticked", row_head="Run"))  # fmt: skip
_h("count", "A whole number the judge enters, such as the number of obstacles passed. It can have a lowest and a highest value.",
   "Nothing is wired in: the judge enters the number.",
   "The number, held between the lowest and highest value.",
   Example("A number below the lowest value (0) becomes 0, one above the highest (5) becomes 5.",
           (Row("Run 1", run=3, out=3), Row("Run 2", run=9, out=5), Row("Run 3", run=-2, out=0)),
           "count", (("run", "Entered"),), "Count", {"min": 0, "max": 5}, row_head="Run"))  # fmt: skip
_h("capped", "A pick from 0 up to a limit, such as \"attempts, up to 3\".",
   "Nothing is wired in: the judge picks the number.",
   "The number picked, never above the limit.",
   Example("The limit is 3: a higher entry counts as 3.",
           (Row("Run 1", run=2, out=2), Row("Run 2", run=7, out=3)),
           "count", (("run", "Entered"),), "Count", {"max": 3}, row_head="Run"))  # fmt: skip
_h("list", "A table of rows the judge fills in, such as the stretches of a track or the victims found. Every field of a row gets its own output.",
   "Nothing is wired in: the judge adds the rows.",
   "One column per field, with one value for each row. Wire a column into Sum, Count yes, Running sum and the like to turn it into a number.",
   Example("One field, \"Points\", can be 0 to 3. The judge entered three rows; the column holds each row's points, never above 3.",
           (Row("Row 1", run={"points": 2}, out=2), Row("Row 2", run={"points": 5}, out=3),
            Row("Row 3", run={"points": 0}, out=0)),
           "points", (("run", "Entered"),), "Points column",
           {"fields": [{"key": "points", "label": "Points", "kind": "capped", "max": 3}]},
           row_head="Row", together={"run": "list"}))  # fmt: skip
_h("time", "The run time in seconds, used to break ties. It can have a limit.",
   "Nothing is wired in: the time is recorded for the run.",
   "The time in seconds, never above the limit.",
   Example("The limit is 300 seconds: a longer run counts as 300.",
           (Row("Run 1", run=95, out=95), Row("Run 2", run=400, out=300)),
           "time", (("run", "Recorded"),), "Seconds", {"limit": 300}, row_head="Run"))  # fmt: skip

# Numbers ------------------------------------------------------------------------------------------

_h("number", "A fixed number you type, up to 6 decimals, such as 1.4.",
   "Nothing is wired in.", "The number.")  # fmt: skip
_h("add", "Adds everything wired in.", "Any number of numbers.", "Their sum.",
   Example("Each team's numbers are added.",
           (Row("Team A", {"terms": [2, 3, 4]}, out=9), Row("Team B", {"terms": [5, F("0.5")]}, out=F("5.5"))),
           "out", (("terms", "Numbers"),), "Sum"))  # fmt: skip
_h("subtract", "Takes b away from a.", "Two numbers: a and b.", "a minus b.",
   Example("b is taken away from a.",
           (Row("Team A", {"a": 10, "b": 4}, out=6), Row("Team B", {"a": 3, "b": 5}, out=-2)),
           "out", (("a", "a"), ("b", "b")), "a \u2212 b"))  # fmt: skip
_h("multiply", "Multiplies everything wired in.", "Any number of numbers.", "Their product.",
   Example("The numbers are multiplied; a factor of 0.5 halves the result.",
           (Row("Team A", {"factors": [8, F("0.5")]}, out=4), Row("Team B", {"factors": [3, 2, 2]}, out=12)),
           "out", (("factors", "Numbers"),), "Product"))  # fmt: skip
_h("divide", "Divides a by b. Dividing by 0 gives 0.", "Two numbers: a and b.", "a divided by b.",
   Example("a is divided by b; a b of 0 gives 0 instead of an error.",
           (Row("Team A", {"a": 9, "b": 4}, out=F("2.25")), Row("Team B", {"a": 5, "b": 0}, out=0)),
           "out", (("a", "a"), ("b", "b")), "a \u00f7 b"))  # fmt: skip
_h("power", "Raises the base to a whole exponent (the exponent is rounded down, from 0 to 1000).",
   "Two numbers: the base and the exponent.", "The base to the power of the exponent.",
   Example("2 to the power of 3 is 2 \u00d7 2 \u00d7 2.",
           (Row("Team A", {"base": 2, "exponent": 3}, out=8), Row("Team B", {"base": 5, "exponent": 0}, out=1)),
           "out", (("base", "Base"), ("exponent", "Exponent")), "Power"))  # fmt: skip
_h("min", "Takes the lowest of the numbers wired in.", "Two or more numbers.", "The lowest.",
   Example("The lowest of each team's numbers.",
           (Row("Team A", {"values": [7, 4, 9]}, out=4), Row("Team B", {"values": [10, 10]}, out=10)),
           "out", (("values", "Numbers"),), "Lowest"))  # fmt: skip
_h("max", "Takes the highest of the numbers wired in.", "Two or more numbers.", "The highest.",
   Example("The highest of each team's numbers.",
           (Row("Team A", {"values": [7, 4, 9]}, out=9), Row("Team B", {"values": [10, 10]}, out=10)),
           "out", (("values", "Numbers"),), "Highest"))  # fmt: skip
_h("round", "Rounds a number to a number of decimals. \"Half up\" rounds 2.5 to 3; \"to the even number\" rounds 2.5 to 2 and 3.5 to 4.",
   "One number.", "The rounded number.",
   Example("Rounded to 0 decimals, half up.",
           (Row("Team A", {"in": F("2.5")}, out=3), Row("Team B", {"in": F("7.4")}, out=7), Row("Team C", {"in": F("-2.5")}, out=-2)),
           "out", (("in", "Number"),), "Rounded", {"decimals": 0, "mode": "up"}))  # fmt: skip

# Compare and choose -------------------------------------------------------------------------------

_h("compare", "Checks how a compares with b: greater than, at least, less than, at most or equal.",
   "Two numbers: a and b.", "Yes or no.",
   Example("Set to \"a is at least b\".",
           (Row("Team A", {"a": 5, "b": 5}, out=True), Row("Team B", {"a": 3, "b": 5}, out=False)),
           "result", (("a", "a"), ("b", "b")), "Yes / no", {"op": "gte"}))  # fmt: skip
_h("if", "Picks one of two numbers by a yes / no.",
   "A yes / no (the condition) and two numbers: then and else.",
   "\"Then\" when the condition is yes, else \"else\".",
   Example("The condition picks which number goes on.",
           (Row("Team A", {"condition": True, "then": 10, "else": 2}, out=10),
            Row("Team B", {"condition": False, "then": 10, "else": 2}, out=2)),
           "out", (("condition", "Condition"), ("then", "Then"), ("else", "Else")), "Result"))  # fmt: skip
_h("and", "Says yes only when every yes / no wired in is yes.", "One or more yes / no.", "Yes or no.",
   Example("One \"no\" is enough for no.",
           (Row("Team A", {"inputs": [True, True]}, out=True), Row("Team B", {"inputs": [True, False]}, out=False)),
           "result", (("inputs", "Inputs"),), "Yes / no"))  # fmt: skip
_h("or", "Says yes when any yes / no wired in is yes.", "One or more yes / no.", "Yes or no.",
   Example("One \"yes\" is enough for yes.",
           (Row("Team A", {"inputs": [False, True]}, out=True), Row("Team B", {"inputs": [False, False]}, out=False)),
           "result", (("inputs", "Inputs"),), "Yes / no"))  # fmt: skip
_h("not", "Turns yes into no and no into yes.", "One yes / no.", "The opposite.")  # fmt: skip

# Rows (tables of one number per row) ---------------------------------------------------------------

_h("sum", "Adds up the numbers of a column.", "A column from a List.", "One number: the total.",
   Example("The column's numbers are added.",
           (Row("Row 1", {"in": 2}), Row("Row 2", {"in": 5}), Row("Row 3", {"in": 1})),
           "out", (("in", "Column"),), "Result", row_head="Row", together={"in": "column"},
           total=8, total_label="Sum"))  # fmt: skip
_h("product", "Multiplies the numbers of a column.", "A column from a List.", "One number: the product.",
   Example("The column's numbers are multiplied.",
           (Row("Row 1", {"in": 2}), Row("Row 2", {"in": 3}), Row("Row 3", {"in": 4})),
           "out", (("in", "Column"),), "Result", row_head="Row", together={"in": "column"},
           total=24, total_label="Product"))  # fmt: skip
_h("count_yes", "Counts the rows of a column that say yes.", "A yes / no column from a List.", "One number: how many rows say yes.",
   Example("Two of the three rows say yes.",
           (Row("Row 1", {"in": True}), Row("Row 2", {"in": False}), Row("Row 3", {"in": True})),
           "out", (("in", "Column"),), "Result", row_head="Row", together={"in": "column"},
           total=2, total_label="Yes rows"))  # fmt: skip
_h("running_count", "For each row: how many rows before it say yes. Good for \"the second checkpoint counts more\".",
   "A yes / no column from a List.", "A column: one number per row.",
   Example("Each row shows the yes rows above it, not itself.",
           (Row("Row 1", {"in": True}, out=0), Row("Row 2", {"in": True}, out=1),
            Row("Row 3", {"in": False}, out=2), Row("Row 4", {"in": True}, out=2)),
           "out", (("in", "Yes / no"),), "Yes rows before", row_head="Row", together={"in": "column"}))  # fmt: skip
_h("running_sum", "For each row: the sum of the rows before it.", "A column from a List.", "A column: one number per row.",
   Example("Each row shows the total of the rows above it, not itself.",
           (Row("Row 1", {"in": 3}, out=0), Row("Row 2", {"in": 2}, out=3), Row("Row 3", {"in": 4}, out=5)),
           "out", (("in", "Number"),), "Sum before", row_head="Row", together={"in": "column"}))  # fmt: skip
_h("lookup", "Picks a number from a table you type. The first entry is number 0; a number too low takes the first entry and too high the last.",
   "One number: which entry.", "The entry at that place.",
   Example("The table is 0, 3, 5, 10.",
           (Row("Team A", {"index": 1}, out=3), Row("Team B", {"index": 2}, out=5),
            Row("Team C", {"index": 9}, out=10), Row("Team D", {"index": -1}, out=0)),
           "out", (("index", "Entry number"),), "Picked", {"values": ["0", "3", "5", "10"]}))  # fmt: skip
_h("final", "The number the run gets. Every rule set has exactly one.",
   "The score, and optionally the raw score shown and the time (tie-break).",
   "Nothing: it is the end of the graph.")  # fmt: skip

# Scoring graphs -----------------------------------------------------------------------------------

_h("assessed", "A document or an interview and what its judges scored for it. Its questions come from the rubric of the one you pick.",
   "Nothing is wired in: the judges' ratings and the team's late penalty are the input.",
   "All questions together, the maximum points, the on-time factor ((100 \u2212 late penalty %) / 100, 1 when on time) and one output per question.")  # fmt: skip
_h("competition", "A run stage, the Technical Challenge or the gameplay place of the league.",
   "Nothing is wired in: the stage's result is the input.",
   "The team's score in it and the maximum.")  # fmt: skip
_h("hand", "A score an organizer types in for each team, such as sportsmanship. Nothing can be wired into it. To use another number for a team with none typed, wire its two outputs into an If.",
   "Nothing: it is an input.",
   "The score typed in (0 when none), and yes / no whether one was typed in.",
   Example("Team A got a score typed in; for Team B nothing was typed, so its score is 0.",
           (Row("Team A", run=4, out=4), Row("Team B", run=None, out=0)),
           "value", (("run", "Typed in"),), "Score"),
   Example("The second output says whether a score was typed in: it can pick between the typed-in score and a computed one in an If.",
           (Row("Team A", run=4, out=True), Row("Team B", run=None, out=False)),
           "typed", (("run", "Typed in"),), "Typed in"))  # fmt: skip
_h("allstages", "The average or the sum of the scores of all run stages of the league (not the Technical Challenge).",
   "Nothing is wired in.", "The average (or sum) of the stages.")  # fmt: skip

_h("avg", "Combines what several judges gave for each question: the plain average, never above the question's maximum.",
   "The judges' ratings from a Document or interview.", "A column: one number per question.",
   Example("Each question's ratings are averaged.",
           (Row("Design", {"scores": {"key": "d", "ratings": [8, 9, 7], "top": 10}}, out=8),
            Row("Code", {"scores": {"key": "c", "ratings": [5, 6, 10], "top": 10}}, out=7),
            Row("Teamwork", {"scores": {"key": "t", "ratings": [4, 5], "top": 10}}, out=F("4.5"))),
           "value", (("scores", "Judges' ratings"),), "Average", row_head="Question", together={"scores": "list"}))  # fmt: skip
_h("trim", "Combines what several judges gave for each question, without the highest and lowest ratings when enough judges rated: it takes out one extreme at each end, so a single odd judge counts less. With fewer judges than the \"from\" number, it is the plain average.",
   "The judges' ratings from a Document or interview.", "A column: one number per question.",
   Example("Drop 1 at each end, from 5 judges. Design has 5 judges: the 3 and the 10 are dropped. Code has 5: the 5 and the 9. Teamwork has only 3, so all count.",
           (Row("Design", {"scores": {"key": "d", "ratings": [9, 9, 10, 3, 9], "top": 10}}, out=9),
            Row("Code", {"scores": {"key": "c", "ratings": [5, 6, 7, 8, 9], "top": 10}}, out=7),
            Row("Teamwork", {"scores": {"key": "t", "ratings": [4, 6, 5], "top": 10}}, out=5)),
           "value", (("scores", "Judges' ratings"),), "Trimmed average", {"drop": 1, "from": 5},
           row_head="Question", together={"scores": "list"}))  # fmt: skip
_h("median", "Combines what several judges gave for each question: the middle rating. With an even number of ratings, the average of the two in the middle.",
   "The judges' ratings from a Document or interview.", "A column: one number per question.",
   Example("Ratings are put in order and the middle one is taken.",
           (Row("Design", {"scores": {"key": "d", "ratings": [7, 8, 9], "top": 10}}, out=8),
            Row("Code", {"scores": {"key": "c", "ratings": [4, 6, 10, 2], "top": 10}}, out=5),
            Row("Teamwork", {"scores": {"key": "t", "ratings": [3], "top": 10}}, out=3)),
           "value", (("scores", "Judges' ratings"),), "Median", row_head="Question", together={"scores": "list"}))  # fmt: skip
_h("mean", "The average of the numbers wired in; 0 when none. Wire the percentages of several documents in to give them equal weight.",
   "One or more numbers.", "Their average.",
   Example("Three documents' percentages for Team A, two for Team B (the third was not handed in and is not wired).",
           (Row("Team A", {"terms": [80, 60, 100]}, out=80), Row("Team B", {"terms": [50, 70]}, out=60)),
           "out", (("terms", "Documents %"),), "Mean"))  # fmt: skip
_h("part_score", "Marks a number as the score of the document or interview it follows, so its pages show this number.",
   "One number.", "The same number.")  # fmt: skip
_h("normalize", "Scales a value so that teams can be compared and added: to a maximum (the value divided by the maximum, times the number to scale to), or to the best team's value, or not at all.",
   "The value, and optionally a maximum (else the one in the settings).",
   "The scaled value. 0 when the maximum, or the best team's value, is 0.",
   Example("\"To the best team\", scaled to 100: the best team gets 100, the others in proportion.",
           (Row("Team A", {"value": 40}, out=100), Row("Team B", {"value": 30}, out=75),
            Row("Team C", {"value": 20}, out=50)),
           "normalized", (("value", "Value"),), "Scaled", {"mode": "best", "to": "100"}),
   Example("\"To the maximum\" (20), scaled to 100: the value divided by 20, times 100.",
           (Row("Team A", {"value": 15}, out=75), Row("Team B", {"value": 20}, out=100),
            Row("Team C", {"value": 5}, out=25)),
           "normalized", (("value", "Value"),), "Scaled", {"mode": "max", "maximum": "20", "to": "100"}))  # fmt: skip
_h("places", "Turns a place into points: the first places get the points you list, every later place the base minus the place, never below 0. No place gives 0.",
   "One number: the place (1 is the best).", "The points.",
   Example("The list is 30, 27, 25 and the base is 28: place 4 gets 28 \u2212 4, place 40 gets 0.",
           (Row("Team A", {"place": 1}, out=30), Row("Team B", {"place": 3}, out=25),
            Row("Team C", {"place": 4}, out=24), Row("Team D", {"place": 40}, out=0)),
           "points", (("place", "Place"),), "Points", {"top": "30, 27, 25", "base": "28"}))  # fmt: skip
_h("weighted", "Adds the parts of the ranking, each times its weight. In \"percent\" the weights are shares of 100; in \"points\" they are plain factors.",
   "One number for each part you listed in the settings.", "The weighted total.",
   Example("Documents weigh 20 %, the run 80 %: each part is multiplied by its share and the results are added.",
           (Row("Team A", {"in.docs": 50, "in.run": 100}, out=90),
            Row("Team B", {"in.docs": 100, "in.run": 50}, out=60)),
           "total", (("in.docs", "Documents (20 %)"), ("in.run", "Run (80 %)")), "Total",
           {"mode": "percent", "entries": [{"key": "docs", "label": "Documents", "weight": "20"},
                                            {"key": "run", "label": "Run", "weight": "80"}]}))  # fmt: skip
_h("result", "The score the team gets. Every scoring graph has exactly one.", "One number: the score.",
   "Nothing: it is the end of the graph.")  # fmt: skip

# Election rules: facts about one person in one election ---------------------------------------------

_SEAT_IN = "Nothing is wired in: the seat is picked in the settings (which seat, Junior or Major, which league)."
_h("seat_now", "Whether the person sits on the region's board today, in the seat you pick: any seat, a chair, a league representative or a member.",
   _SEAT_IN, "Yes when the person holds such a seat today, else no.")  # fmt: skip
_h("seat_terms", "How many terms the person has served in the seat you pick, one after the other. A break shorter than the number of years in the settings does not start the count again.",
   _SEAT_IN, "The number of terms in the person's latest row of terms; 0 for somebody who never held the seat.")  # fmt: skip
_h("seat_years", "How long ago the person's last term in the seat you pick ended.",
   _SEAT_IN, "The whole years since that term ended (0 while it runs, and for somebody who never held the seat), and whether the person held the seat before.")  # fmt: skip
_h("region_part", "Whether the person has a part in the region: founder, institution admin, mentor of a team or board member.",
   "Nothing is wired in.", "Yes or no.")  # fmt: skip
_h("team_mentor", "Whether the person is the mentor of a team that its institution has confirmed, when a site admin has confirmed the institution. The setting says which league the team must be in.",
   "Nothing is wired in.", "Yes or no.")  # fmt: skip
_h("institution_admin", "Whether the person acts for an institution of the region that a site admin has confirmed.",
   "Nothing is wired in.", "Yes or no.")  # fmt: skip
_h("slot_position", "Whether the person is an RCF trustee, a RoboCupJunior executive or a committee member. These positions are kept in the slot manager, which the scoreboard cannot read yet.",
   "Nothing is wired in.", "Always no, until the scoreboard can read the slot manager.")  # fmt: skip
_h("may_stand", "The answer of the rule: whether the person may stand as a candidate. Every rule has exactly one.",
   "One yes / no.", "Nothing: it is the end of the graph.")  # fmt: skip
_h("has_vote", "The answer of the rule: whether the person votes. The setting says how many votes: one each, or one for each confirmed team the person mentors.",
   "One yes / no.", "Nothing: it is the end of the graph.")  # fmt: skip
