"""What each kind of flow node does, in plain words: the text of the info button beside it in the Flow tab's
palette (``RuleGraph.helpTip``, the rule graph editor's). One entry per palette type key of
:mod:`rescue.judge.flow_graph`; ``example`` is a small table (``steps``, ``head``, ``rows``), as in
:mod:`core.rule_graph.node_help`."""

from __future__ import annotations


def _h(what: str, inputs: str, output: str, steps: str, head: list, rows: list) -> dict:
    return {
        "what": what,
        "inputs": inputs,
        "output": output,
        "examples": [{"steps": steps, "head": head, "rows": rows}],
    }


def _fact(what: str, output: str, steps: str, head: list, rows: list) -> dict:
    return _h(what, "Nothing is wired in.", output, steps, head, rows)


YES_NO_HEAD = ["Judge's answer", "Value"]

HELP = {
    "loop": _h(
        "Starts the Run flow. It goes through the stretches of a Line map or the tiles of a Maze map, or runs once, "
        "and each pass starts what is wired to it. It is the Run flow's first node.",
        "Nothing is wired in.",
        "A loop signal: wire it to a Show or Hide action to make a group appear once per stretch or tile.",
        "Loop over the stretches: the group shows once for each stretch of the run.",
        ["Pass", "Group shows"],
        [["Stretch 1", "yes"], ["Stretch 2", "yes"], ["Stretch 3", "yes"]],
    ),
    "src_answer": _fact(
        "The answer the judge gave to a Yes/No question or a checkbox of this screen. Pick the block in the node's settings.",
        "Yes or No. It has no value until the judge has answered.",
        "The block is “Checkpoint reached”.",
        YES_NO_HEAD,
        [["Judge taps Yes", "Yes"], ["Judge taps No", "No"], ["Not answered yet", "no value"]],
    ),
    "src_other": _fact(
        "The answer to a question in another group. Use it when a group needs to know what the judge answered somewhere else.",
        "Yes or No. It has no value until the judge has answered.",
        "A question in the Stretch group, read from the Evacuation zone group.",
        YES_NO_HEAD,
        [["Judge taps Yes", "Yes"], ["Not answered yet", "no value"]],
    ),
    "src_m_kind": _fact(
        "The kind of the tile the judge is on: normal, blue or black. It comes from the map.",
        "Normal tile, Blue tile or Black tile. Wire it to an is node.",
        "The judge taps a tile on the map.",
        ["Tile", "Value"],
        [
            ["A normal tile", "Normal tile"],
            ["A blue tile", "Blue tile"],
            ["A black tile", "Black tile"],
        ],
    ),
    "src_m_zone": _fact(
        "Whether this stretch holds the evacuation zone. It comes from the map.",
        "Yes or No.",
        "A map with three stretches and the zone in the last one.",
        ["Stretch", "Value"],
        [["Stretch 1", "No"], ["Stretch 2", "No"], ["Stretch 3", "Yes"]],
    ),
    "src_m_has_zone": _fact(
        "Whether the map has an evacuation zone at all. It comes from the map.",
        "Yes or No.",
        "A map without a zone: the last stretch asks Reached the end.",
        ["Map", "Value"],
        [["A map with an evacuation zone", "Yes"], ["A map without one", "No"]],
    ),
    "src_m_victims": _fact(
        "The number of victims placed on the map. It comes from the map.",
        "A number. Wire it to a compare node.",
        "A map with three victims.",
        ["Map", "Value"],
        [["A map with three victims", "3"]],
    ),
    "src_m_linear": _fact(
        "Whether the tile the judge is on is linear or floating. The map builder works this out from the walls.",
        "Linear or Floating. Wire it to an is node.",
        "The judge taps a tile on the map.",
        ["Tile", "Value"],
        [
            ["A linear tile", "Linear"],
            ["A floating tile", "Floating"],
        ],
    ),
    "src_r_clock": _fact(
        "Whether the clock of the run is running now.",
        "Yes or No.",
        "The judge has not pressed Start yet, then does.",
        ["Moment", "Value"],
        [["Before Start", "No"], ["After Start", "Yes"]],
    ),
    "src_r_left": _fact(
        "How many seconds are left of the run's time limit.",
        "A number of seconds. Wire it to a compare node.",
        "A run with a time limit of 5 minutes.",
        ["Moment", "Value"],
        [["At the start", "300"], ["After 4 minutes", "60"]],
    ),
    "src_r_round": _fact(
        "The number of the round of this run: 1 for R1, 2 for R2, and so on.",
        "A number. Wire it to a compare node.",
        "Three rounds in a tournament.",
        ["Run", "Value"],
        [["A run in R1", "1"], ["A run in R3", "3"]],
    ),
    "src_r_last": _fact(
        "Whether the stretch the judge is on is the last one of the route.",
        "Yes or No.",
        "A route with three stretches.",
        ["Stretch", "Value"],
        [["Stretch 1", "No"], ["Stretch 2", "No"], ["Stretch 3", "Yes"]],
    ),
    "cond": _h(
        "Yes when the value that comes in is the one you pick. For a question the choice is Yes or No; for a tile's kind it is one of the kinds.",
        "One value: a source with a choice (a block's answer, the tile's kind, the zone, the clock).",
        "Yes or No. It is No when the value is another one or not there yet.",
        "The node is “is No”, wired to “Checkpoint reached”.",
        ["Judge's answer", "Output"],
        [["No", "Yes"], ["Yes", "No"], ["Not answered yet", "No"]],
    ),
    "cmp": _h(
        "Yes when a number compares to the number N you set, with <, ≤, =, ≥ or >.",
        "One number: a source with a number (victims on the map, time left, the round).",
        "Yes or No.",
        "The node is “≥ 60” on the seconds left.",
        ["Seconds left", "Output"],
        [["90", "Yes"], ["60", "Yes"], ["30", "No"]],
    ),
    "and": _h(
        "Yes when every input is yes.",
        "Two or more yes/no values.",
        "Yes or No.",
        "Two inputs: the stretch holds the zone, and the clock is running.",
        ["Zone", "Clock", "Output"],
        [["Yes", "Yes", "Yes"], ["Yes", "No", "No"], ["No", "Yes", "No"]],
    ),
    "or": _h(
        "Yes when at least one input is yes.",
        "Two or more yes/no values.",
        "Yes or No.",
        "Two inputs: it is the last stretch, or fewer than 60 seconds are left.",
        ["Last stretch", "Under 60 s", "Output"],
        [["Yes", "No", "Yes"], ["No", "Yes", "Yes"], ["No", "No", "No"]],
    ),
    "not": _h(
        "Turns yes into no and no into yes.",
        "One yes/no value.",
        "Yes or No.",
        "The input is “the clock is running”.",
        ["Input", "Output"],
        [["Yes", "No"], ["No", "Yes"]],
    ),
    "act_show": _h(
        "Makes a group or a block visible while its input is yes.",
        "A loop signal or a yes/no value. The action works when any of its inputs is yes.",
        "Nothing: the screen changes. It has no effect on the score.",
        "Show the Evacuation zone group when the stretch holds the zone.",
        ["Stretch", "Evacuation zone"],
        [["Stretch 1", "hidden"], ["Stretch 3 (holds the zone)", "shown"]],
    ),
    "act_hide": _h(
        "Hides a group or a block while its input is yes.",
        "A loop signal or a yes/no value. The action works when any of its inputs is yes.",
        "Nothing: the screen changes. It has no effect on the score.",
        "Hide “Exit bonus” until the zone is reached.",
        ["Zone reached", "Exit bonus"],
        [["No", "shown"], ["Yes", "hidden"]],
    ),
    "act_enable": _h(
        "Lets the judge use a block while its input is yes.",
        "A loop signal or a yes/no value. The action works when any of its inputs is yes.",
        "Nothing: the screen changes. It has no effect on the score.",
        "Enable the Lack of progress stepper once the clock runs.",
        ["Clock running", "Stepper"],
        [["No", "locked"], ["Yes", "usable"]],
    ),
    "act_disable": _h(
        "Greys a block out while its input is yes, so the judge cannot use it.",
        "A loop signal or a yes/no value. The action works when any of its inputs is yes.",
        "Nothing: the screen changes. It has no effect on the score.",
        "Disable “Checkpoint reached” on the last stretch.",
        ["Last stretch", "Question"],
        [["No", "usable"], ["Yes", "locked"]],
    ),
    "act_switch": _h(
        "Draws another group's blocks in this group's tile while its input is yes.",
        "A loop signal or a yes/no value. The action works when any of its inputs is yes.",
        "Nothing: the screen changes. It has no effect on the score.",
        "Draw the Blue tile group in the tile when the tile is blue.",
        ["Tile kind", "Group on the tile"],
        [["Normal tile", "Run"], ["Blue tile", "Blue tile"]],
    ),
    "act_advance": _h(
        "Closes the stretch and opens the next one while its input is yes.",
        "A loop signal or a yes/no value. The action works when any of its inputs is yes.",
        "Nothing: the screen changes. It has no effect on the score.",
        "Advance when the judge says “Checkpoint reached: Yes”.",
        ["Judge's answer", "Stretch"],
        [["Yes", "next one"], ["No", "same one"]],
    ),
    "act_back": _h(
        "Goes back to the stretch before while its input is yes.",
        "A loop signal or a yes/no value. The action works when any of its inputs is yes.",
        "Nothing: the screen changes. It has no effect on the score.",
        "Go back when the judge taps the Back button.",
        ["Button", "Stretch"],
        [["Not tapped", "same one"], ["Tapped", "the one before"]],
    ),
    "act_set": _h(
        "Sets a score value to the number N while its input is yes, whatever was entered. The judge's own stepper is locked.",
        "A loop signal or a yes/no value. The action works when any of its inputs is yes.",
        "Nothing is wired out. It changes the score and belongs to the rule set, so every stage on the rule set gets it.",
        "Set Lack of progress to 3 when the checkpoint is not reached.",
        ["Checkpoint reached", "Lack of progress"],
        [["Yes", "what the judge entered"], ["No", "3"]],
    ),
    "act_add": _h(
        "Adds N to a score value while its input is yes, on top of what the judge entered.",
        "A loop signal or a yes/no value. The action works when any of its inputs is yes.",
        "Nothing is wired out. It changes the score and belongs to the rule set, so every stage on the rule set gets it.",
        "Add 1 to Lack of progress when the checkpoint is not reached.",
        ["Judge entered", "Checkpoint reached", "Lack of progress"],
        [["2", "Yes", "2"], ["2", "No", "3"]],
    ),
    "act_raise": _h(
        "Raises a score value to at least N while its input is yes. A value that is already higher stays.",
        "A loop signal or a yes/no value. The action works when any of its inputs is yes.",
        "Nothing is wired out. It changes the score and belongs to the rule set, so every stage on the rule set gets it.",
        "Raise Lack of progress to at least 3 when the checkpoint is not reached.",
        ["Judge entered", "Checkpoint reached", "Lack of progress"],
        [["1", "No", "3"], ["5", "No", "5"], ["1", "Yes", "1"]],
    ),
}
