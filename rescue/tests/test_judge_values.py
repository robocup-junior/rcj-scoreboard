"""Judge input to run values: each row source, map and judge fields, limits, the element types an
organizer adds and the controls' rules."""

import copy
import json

import pytest

from core.rule_graph.evaluate import evaluate
from rescue.judge.rows import Placed, line_stretches
from rescue.judge.values import build_values
from rescue.maps import format as map_format
from rescue.models import RescueRun
from rescue.rules import library, service
from rescue.rules.models import RescueRuleSet
from rescue.run_writes import InvalidJudgeLog
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.graph_builder import GraphBuilder
from rescue.tests.line_map_helpers import (
    ZONE_MARKS,
    ZONE_ROWS,
    ZONE_WALLS,
    line_doc,
)
from rescue.tests.maze_map_editor_helpers import maze_document
from rescue.tests.views_helpers import _map_with_two_checkpoints, _run_stage

ENTRIES = {
    e["name"]: e["definition"]
    for e in json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
}
LINE, ENTRY = ENTRIES["Rescue Line 2027"], ENTRIES["Rescue Line Entry 2026"]
MAZE, SIM = ENTRIES["Rescue Maze 2027"], ENTRIES["Rescue Simulation 2027"]


def layout_of(graph):
    """The layout in force for a rule set that stores none."""
    return RescueRuleSet(definition=graph, layout={}).effective_layout()


def line_map(**changes):
    """A Line map document: the helper's map with ``changes`` on top."""
    return {**_map_with_two_checkpoints(), **changes}


def maze_map(*placed, size=2):
    """A maze document of ``placed`` (``(type, x, y, z[, wall[, attrs]])``) on one floor with a start
    tile in the corner."""
    return maze_document(size=(size, size, 1), placed=placed)


# --- row sources ----------------------------------------------------------------------------


@pytest.mark.sweep
def test_stretches_and_the_last_stretch_come_from_the_path_and_the_lack_of_progress_from_the_judge():
    values = build_values(
        layout_of(LINE),
        LINE,
        line_map(),
        {"in_stretches": {"cp:2": {"lop": 2}}, "list1": {"last": {"lop": 1}}},
        controls={"reached": {"cp:1": True, "cp:2": True}},
    )
    assert values["in_stretches"] == [{"tiles": 1, "lop": 0}, {"tiles": 3, "lop": 2}]
    # the course ends on the second checkpoint: nothing after it, whatever the field's Lowest is
    assert values["list1"] == [{"tiles": 0, "lop": 1, "_void": ("tiles",)}]


@pytest.mark.sweep
def test_ticks_are_one_row_per_placed_element_and_a_weighted_item_repeats_per_copy():
    # out to a dead end and back: every tile is driven over in both directions
    definition = line_doc(
        ["h* h h dead_w"],
        {(0, 0): {"obstacle": 2}, (1, 0): {"obstacle": 1}, (2, 0): {"speedbump": 3}},
    )
    inputs = {"in_obstacle": {"obstacle@0,0,0#0": True, "obstacle@1,0,0#1": True}}
    values = build_values(layout_of(LINE), LINE, definition, inputs)
    # route order, a row per direction; two obstacles on one tile are two ticks
    assert values["in_obstacle"] == [
        {"done": True},
        {"done": True},
        {"done": False},
        {"done": True},
        {"done": False},
        {"done": False},
    ]
    assert values["in_speedbump"] == [{"done": False}] * 2  # once per tile and direction


@pytest.mark.sweep
def test_blue_tiles_and_victims_are_rows_of_their_placed_elements_in_cell_key_order():
    definition = maze_map(
        ("psi", 0, 0, 0, "north"),
        ("omega", 0, 0, 0, "west"),
        ("checkpoint", 0, 1, 0),
        ("blue", 1, 0, 0),
    )
    inputs = {
        "in_blue": {"blue@1,0,0#0": {"visits": 2}},
        "in_victims": {"psi@0,0,0#north": {"scored": True, "kits": 1}},
        "in_checkpoint": {"checkpoint@0,1,0#0": True},
    }
    values = build_values(layout_of(MAZE), MAZE, definition, inputs)
    assert values["in_blue"] == [{"visits": 2}]
    assert [r["state"] for r in values["in_victims"]] == ["stable", "unharmed"]
    assert [r["scored"] for r in values["in_victims"]] == [True, False]
    assert values["in_victims"][0]["kits"] == 1
    assert values["in_checkpoint"] == [{"done": True}]


@pytest.mark.sweep
def test_the_victims_the_judge_adds_are_the_rows_of_the_added_source():
    inputs = {"in_order": [{"kind": "dead"}, {"kind": "live"}]}
    definition = line_map(victims={"live": 1, "dead": 1})
    values = build_values(layout_of(LINE), LINE, definition, inputs)
    assert values["in_order"] == [{"kind": "dead"}, {"kind": "live"}]


@pytest.mark.sweep
def test_derived_counts_come_from_the_other_entries_and_the_map():
    # one checkpoint before the zone's entrance, one after the exit: the evacuation stretch is the second
    definition = line_doc(
        ZONE_ROWS,
        {(0, 0): {"checkpoint": True}, (5, 1): {"checkpoint": True}, **ZONE_MARKS},
        walls=ZONE_WALLS,
    )
    definition["victims"] = {"live": 2, "dead": 1}
    inputs = {
        "in_stretches": {"cp:1": {"lop": 1}, "cp:2": {"lop": 2}},
        "in_last": {"last": {"lop": 4}},
    }
    values = build_values(layout_of(ENTRY), ENTRY, definition, inputs, entry=True)
    assert (values["in_lops_total"], values["in_evac_lop"], values["in_live"]) == (7, 2, 2)


@pytest.mark.sweep
def test_time_is_the_clock_and_a_count_is_what_was_entered():
    layout = layout_of(SIM)
    assert build_values(layout, SIM, None, {"in_score": 40}, clock=65) == {
        "in_score": 40,
        "in_time": 65,
    }
    assert "in_time" not in build_values(layout, SIM, None, {})  # no clock yet: nothing recorded


# --- map fields and judge fields -------------------------------------------------------------


@pytest.mark.sweep
def test_a_map_field_cannot_be_entered_by_the_judge_but_a_judge_field_can():
    definition = maze_map(("phi", 0, 0, 0, "north"))
    entered = {"in_victims": {"phi@0,0,0#north": {"type": "other", "state": "stable", "kits": 2}}}
    (row,) = build_values(layout_of(MAZE), MAZE, definition, entered)["in_victims"]
    assert (row["type"], row["state"], row["kits"]) == ("smiley", "harmed", 2)


def test_a_cognitive_target_takes_its_state_from_its_rings_and_the_tile_kind_from_the_walls():
    rings = {"rings": ["G", "G", "Y", "Y", "Y"]}
    # a 5 x 5 maze with the start in the corner: the tile beside the border is linear, the middle floats
    definition = maze_map(
        ("cognitive", 2, 2, 0, "north", rings), ("cognitive", 4, 2, 0, "north", rings), size=5
    )
    rows = build_values(layout_of(MAZE), MAZE, definition, {})["in_victims"]
    assert [(r["type"], r["state"], r["tile"]) for r in rows] == [
        ("other", "harmed", "floating"),
        ("other", "harmed", "linear"),
    ]


@pytest.mark.sweep
def test_a_victims_list_without_a_tile_field_gets_no_tile_kind():
    layout = layout_of(MAZE)
    del layout["inputs"]["in_victims"]["fields"]["tile"]
    definition = maze_map(("phi", 0, 0, 0, "north"))
    (row,) = build_values(layout, MAZE, definition, {})["in_victims"]
    assert "tile" not in row and row["state"] == "harmed"


@pytest.mark.sweep
def test_a_smiley_row_takes_its_state_from_the_attribute_the_organizer_set():
    definition = maze_map(("smiley", 0, 0, 0, "north"))
    victim = next(e for e in definition["elements"] if e["type"] == "smiley")
    victim["attrs"]["state"] = "unharmed"
    (row,) = build_values(layout_of(MAZE), MAZE, definition, {})["in_victims"]
    assert (row["type"], row["state"]) == ("smiley", "unharmed")


# --- limits and unknown ids ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("graph", "definition", "inputs", "clock"),
    [
        (LINE, line_map(), {"nope": True}, None),  # an input the layout has no entry for
        (LINE, line_map(), {"in_obstacle": {"obstacle@9,9,9#0": True}}, None),  # unknown element
        (LINE, line_map(), {"in_stretches": {"cp:7": {"lop": 1}}}, None),  # unknown row
        (LINE, line_map(), {"in_stretches": {"cp:1": {"nope": 1}}}, None),  # unknown field
        (LINE, line_map(), {"in_stretches": {"cp:1": {"lop": -1}}}, None),  # under the lowest
        (LINE, line_map(), {"in_stretches": {"cp:1": {"lop": "1"}}}, None),  # not a number
        (LINE, line_map(), {"in_stretches": {"cp:1": {"lop": True}}}, None),  # a bool is no number
        (LINE, line_map(), {"in_exit": 1}, None),  # a tick is true or false
        (LINE, line_map(), {"in_order": [{"kind": "dead"}] * 2}, None),  # the map has 1 dead victim
        (LINE, line_map(), {"in_order": [{"kind": "angel"}]}, None),  # not an option
        (LINE, line_map(), {}, 481),  # past the Time limit (480)
        (SIM, None, {"in_score": -1001}, None),  # under the lowest score
        (SIM, None, {"in_time": 5}, None),  # the clock is not typed
    ],
)
def test_an_entry_that_does_not_fit_the_map_or_its_limits_is_refused(
    graph, definition, inputs, clock
):
    definition = definition and {**definition, "victims": {"live": 2, "dead": 1}}
    with pytest.raises(InvalidJudgeLog):
        build_values(layout_of(graph), graph, definition, inputs, clock=clock)


# --- element types the organizer adds --------------------------------------------------------


TUNNEL = {"id": "tunnel", "name": "Tunnel", "placement": "icon", "link": {"input": "in_tunnel"}}
PLAIN = {"id": "plain", "name": "Plain", "placement": "icon"}  # linked to nothing: no row


def test_a_type_linked_to_an_extra_ticks_input_puts_a_row_per_placed_element():
    b = GraphBuilder("line", "Tunnels")
    b.add("in_tunnel", "ticks", "Tunnel")
    definition = map_format.read(
        {
            **map_format.empty("line"),
            "types": [TUNNEL, PLAIN],
            "elements": [
                {"id": f"{t}@{x},0,0#0", "type": t, "tile": [x, 0, 0], "attrs": {}}
                for t, x in (("tunnel", 0), ("tunnel", 1), ("plain", 1))
            ],
        }
    )
    values = build_values(
        layout_of(b.graph), b.graph, definition, {"in_tunnel": {"tunnel@1,0,0#0": True}}
    )
    assert values["in_tunnel"] == [{"done": False}, {"done": True}]


@pytest.mark.sweep
def test_a_type_that_fixes_values_of_a_victims_row_makes_rows_of_its_placed_elements():
    tau = {
        "id": "tau",
        "name": "TAU victim",
        "placement": "wall",
        "link": {"input": "in_victims", "values": {"type": "smiley", "state": "stable"}},
    }
    # a 5 x 5 maze: the middle (5, 5) floats and the tile beside the border (9, 5) is linear
    definition = maze_map(("phi", 2, 2, 0, "north"), size=5)
    definition = map_format.read(
        {
            **definition,
            "types": [*definition["types"], tau],
            "elements": [
                *definition["elements"],
                {
                    "id": "tau@4,2,0#north",
                    "type": "tau",
                    "tile": [4, 2, 0],
                    "wall": "north",
                    "attrs": {},
                },
            ],
        }
    )
    inputs = {"in_victims": {"tau@4,2,0#north": {"scored": True}}}
    rows = build_values(layout_of(MAZE), MAZE, definition, inputs)["in_victims"]
    assert [(r["type"], r["state"], r["tile"], r["scored"]) for r in rows] == [
        ("smiley", "harmed", "floating", False),  # the phi of the middle tile
        ("smiley", "stable", "linear", True),  # the tau element beside the border
    ]


# --- controls --------------------------------------------------------------------------------

REACHED = {
    "label": "Checkpoint reached",
    "kind": "yesno",
    "per": "round",
    "when": [
        {"is": True, "do": [{"op": "advance"}]},
        {"is": False, "do": [{"op": "add", "input": "in_stretches", "field": "lop", "n": 1}]},
    ],
}


def lops(controls, layout_change=None, entered=1):
    layout = layout_of(LINE)
    layout["controls"] = {"reached": copy.deepcopy(REACHED)}
    layout["score_rules"] = []  # the starter's own rule would raise the entry too
    if layout_change:
        layout_change(layout["controls"]["reached"])
    inputs = {"in_stretches": {"cp:1": {"lop": entered}}}
    values = build_values(layout, LINE, line_map(), inputs, controls=controls)
    return [r["lop"] for r in values["in_stretches"]]


def test_a_control_adds_to_its_own_row_and_unsetting_it_gives_the_judges_entry_back():
    assert lops({"reached": {"cp:1": False}}) == [2, 0]
    assert lops({"reached": {"cp:1": True}}) == [1, 0]  # advance scores nothing
    assert lops({"reached": {"cp:1": None}}) == [1, 0]  # Undo by unset
    assert lops({}) == [1, 0]


def test_a_set_rule_beats_what_was_entered_and_any_add_and_the_result_is_clamped():
    def set_three(control):
        control["when"][1]["do"].append(
            {"op": "set", "input": "in_stretches", "field": "lop", "value": 3}
        )

    assert lops({"reached": {"cp:1": False}}, set_three) == [3, 0]

    def take_away(control):
        control["when"][1]["do"][0]["n"] = -5

    assert lops({"reached": {"cp:1": False}}, take_away) == [0, 0]  # not below the lowest


def _an_at_least_rule_raises_the_entry_to_its_number_and_never_lowers_it():
    def raise_to_three(control):
        control["when"][1]["do"] = [
            {"op": "at_least", "input": "in_stretches", "field": "lop", "value": 3}
        ]

    no = {"reached": {"cp:1": False}}
    assert lops(no, raise_to_three, entered=1) == [3, 0]
    assert lops(no, raise_to_three, entered=4) == [4, 0]  # more than that stays
    assert lops({"reached": {"cp:1": True}}, raise_to_three, entered=1) == [1, 0]  # Yes: entry
    assert lops({"reached": {"cp:1": None}}, raise_to_three, entered=4) == [4, 0]  # Undo: entry

    def add_then_raise(control):  # adds first, then the floor, then a set wins over both
        raise_to_three(control)
        control["when"][1]["do"].insert(
            0, {"op": "add", "input": "in_stretches", "field": "lop", "n": 1}
        )

    assert lops(no, add_then_raise, entered=1) == [3, 0]  # 1 + 1 = 2, raised to 3
    assert lops(no, add_then_raise, entered=4) == [5, 0]  # 4 + 1 = 5 is above the floor

    def raise_and_set(control):
        add_then_raise(control)
        control["when"][1]["do"].append(
            {"op": "set", "input": "in_stretches", "field": "lop", "value": 2}
        )

    assert lops(no, raise_and_set, entered=4) == [2, 0]


def test_a_control_that_fills_a_tick_field_sets_it_from_its_value():
    layout = layout_of(ENTRY)
    layout["controls"] = {
        "reached": {**REACHED, "fills": {"input": "in_stretches", "field": "reached"}}
    }
    values = build_values(
        layout, ENTRY, line_map(), {}, controls={"reached": {"cp:1": True, "cp:2": False}}
    )
    assert [r["reached"] for r in values["in_stretches"]] == [True, False]


A_LINE_STRETCH_COUNTS_ITS_TILES_ONLY_WHEN_THE_JUDGE_SAID_IT_WAS_REACHED_CASES = [
    ({}, False, []),  # nothing answered: nothing counts
    ({"cp:1": False}, False, []),
    ({"cp:1": True}, False, ["cp:1"]),
    ({"cp:1": True}, True, ["cp:1", "last"]),  # the last stretch counts by the exit tick
]


def _a_line_stretch_counts_its_tiles_only_when_the_judge_said_it_was_reached(
    answers, exit_, counted
):
    layout = layout_of(LINE)
    layout["inputs"]["list1"] = {
        "enter": "panel",
        "rows": "last_stretch",
        "fields": {"tiles": "map", "lop": "judge"},
    }
    doc = line_doc(["h* h h h h"], {(1, 0): {"checkpoint": True}, (2, 0): {"checkpoint": True}})
    values = build_values(layout, LINE, doc, {"in_exit": exit_}, controls={"reached": answers})
    rows = dict(zip(["cp:1", "cp:2"], values["in_stretches"], strict=False))
    rows["last"] = values["list1"][0]
    assert sorted(k for k, r in rows.items() if r["tiles"]) == sorted(counted)


def last_stretch_tiles(graph, doc, inputs, controls) -> int:
    layout = layout_of(graph)
    layout["inputs"]["list1"] = {
        "enter": "panel",
        "rows": "last_stretch",
        "fields": {"tiles": "map", "lop": "judge"},
    }
    return build_values(layout, graph, doc, inputs, controls=controls)["list1"][0]["tiles"]


REACHED_THE_END_COUNTS_THE_LAST_STRETCH_ONLY_ON_A_MAP_WITHOUT_A_ZONE_CASES = [
    ({}, True),
    ({"zone_entrance": "south"}, False),
]


def _reached_the_end_counts_the_last_stretch_only_on_a_map_without_a_zone(zone, counts):
    doc = line_doc(["h* h h h"], {(0, 0): zone, (1, 0): {"checkpoint": True}})
    answered = {"finished": {"last": True}}
    assert bool(last_stretch_tiles(LINE, doc, {}, answered)) is counts
    assert not last_stretch_tiles(LINE, doc, {}, {"finished": {"last": False}})


def _an_exit_tick_not_bound_as_the_exit_counts_when_the_zone_exit_type_links_it():
    graph = copy.deepcopy(LINE)
    next(n for n in graph["nodes"] if n["id"] == "in_exit")["binds"] = ""
    doc = line_doc(
        ["h* h h h"],
        {(0, 0): {"zone_entrance": "south"}, (2, 0): {"zone_exit": "south"}},
    )
    assert not last_stretch_tiles(graph, doc, {"in_exit": True}, {})
    for kind in doc["types"]:
        if kind["id"] == "zone_exit":
            kind["link"] = {"input": "in_exit", "values": {}}
    assert last_stretch_tiles(graph, doc, {"in_exit": True}, {})


def _an_unanswered_stretch_scores_nothing_although_the_field_wants_one_tile_at_least():
    start = evaluate(LINE, build_values(layout_of(LINE), LINE, line_map(), {}))
    assert start.score == 5  # showed up, nothing else


def _an_empty_path_gives_the_last_stretch_no_tiles_not_minus_one():
    empty = line_map()
    empty["route"] = {**empty["route"], "passages": []}
    assert line_stretches(empty)[-1]["tiles"] == 0


# --- score rules and the facts they read --------------------------------------------------------


def rule(if_, op, input_id, scope, number, field=None):
    return {
        "id": "r",
        "if": if_,
        "op": op,
        "input": input_id,
        **({"field": field} if field else {}),
        "n" if op == "add" else "value": number,
        "scope": scope,
    }


def _a_score_rule_reads_the_stretch_that_holds_the_zone_and_the_answer_of_its_row():
    definition = line_doc(
        ZONE_ROWS,
        {(0, 0): {"checkpoint": True}, (5, 1): {"checkpoint": True}, **ZONE_MARKS},
        walls=ZONE_WALLS,
    )
    layout = layout_of(ENTRY)
    layout["score_rules"] = [
        rule({"is": {"map": "zone"}, "value": "yes"}, "add", "in_stretches", "stretch", 1, "lop"),
        rule(
            {"is": {"answer": "reached"}, "value": "no"}, "set", "in_stretches", "stretch", 6, "lop"
        ),
    ]
    inputs = {"in_stretches": {"cp:1": {"lop": 1}, "cp:2": {"lop": 2}}}

    def lops(controls):
        values = build_values(layout, ENTRY, definition, inputs, controls=controls, entry=True)
        return [r["lop"] for r in values["in_stretches"]]

    assert lops({}) == [1, 3]  # only the second stretch holds the zone
    assert lops({"reached": {"cp:1": False}}) == [
        6,
        3,
    ]  # the answer is read at the row's own stretch


def _a_score_rule_reads_the_clock_the_time_left_and_a_run_scoped_answer():
    layout = layout_of(SIM)
    layout["controls"] = {"ok": {"label": "Ok", "kind": "yesno", "per": "run"}}
    layout["score_rules"] = [
        rule({"is": {"run": "clock"}, "value": "yes"}, "add", "in_score", "run", 1),
        rule({"cmp": {"run": "left"}, "op": "≥", "n": 500}, "add", "in_score", "run", 10),
        rule({"is": {"answer": "ok"}, "value": "yes"}, "add", "in_score", "run", 100),
    ]

    def score(**kwargs):
        return build_values(layout, SIM, None, {"in_score": 40}, **kwargs)["in_score"]

    assert score() == 50  # the clock has not started: the whole 600 seconds are left
    assert score(clock=65) == 50  # 535 seconds left
    assert score(clock=105) == 40  # 495
    assert score(clock_running=True) == 51
    assert score(controls={"ok": {"run": True}}) == 150


def _a_score_rule_reads_the_round_number_from_the_round_name_in_a_run_row_and_a_tile_row():
    layout = layout_of(SIM)
    layout["score_rules"] = [
        rule({"cmp": {"run": "round"}, "op": "=", "n": 2}, "add", "in_score", "run", 5)
    ]

    def score(name):
        return build_values(layout, SIM, None, {"in_score": 0}, round_name=name)["in_score"]

    assert (score("Round 2"), score("R2 final"), score("Round 3"), score("")) == (5, 5, 0, 0)

    maze = layout_of(MAZE)
    maze["score_rules"] = [
        rule({"cmp": {"run": "round"}, "op": "=", "n": 4}, "add", "in_lop", "tile", 1)
    ]
    definition = maze_map(("blue", 1, 0, 0))
    inputs = {"in_blue": {"blue@1,0,0#0": {"visits": 1}}}
    for name, expected in (("Round 4", 1), ("Round 1", 0)):
        values = build_values(maze, MAZE, definition, inputs, round_name=name)
        assert values["in_lop"] == expected


def _a_tile_rule_reads_the_tile_kind_and_the_tiles_the_judge_entered_rows_for():
    definition = maze_map(("blue", 1, 0, 0), ("black", 0, 1, 0))
    layout = layout_of(MAZE)
    layout["controls"] = {"seen": {"label": "Seen", "kind": "yesno", "per": "tile"}}
    layout["score_rules"] = [
        rule({"is": {"map": "kind"}, "value": "blue"}, "add", "in_lop", "tile", 2),
        rule({"is": {"answer": "seen"}, "value": "yes"}, "add", "in_misid", "tile", 1),
    ]
    inputs = {"in_blue": {"blue@1,0,0#0": {"visits": 1}}}

    def counts(controls=None):
        values = build_values(layout, MAZE, definition, inputs, controls=controls)
        return values["in_lop"], values["in_misid"]

    assert counts() == (2, 0)  # the blue tile has rows; the black one has none
    assert counts({"seen": {"0,1,0": True}}) == (2, 1)  # an answered tile is a row too
    assert build_values(layout, MAZE, definition, {})["in_lop"] == 0


def test_a_control_the_layout_does_not_have_is_refused():
    with pytest.raises(InvalidJudgeLog):
        build_values(layout_of(LINE), LINE, line_map(), {}, controls={"nope": {"cp:1": True}})


# --- the service ----------------------------------------------------------------------------


@pytest.mark.sweep
@pytest.mark.django_db
def test_compute_from_inputs_scores_under_the_current_version_and_stores_a_v2_log():
    stage = _run_stage()
    run = RescueRunFactory(
        stage=stage, map=RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    )
    log = {
        "v": 2,
        "inputs": {"in_stretches": {"cp:1": {"lop": 1}}, "in_exit": True},
        "clock": {"seconds": 120},
    }
    fields = service.compute_from_inputs(run, log)
    rule_set = service.rule_set_for(stage)
    assert fields["rule_version"] == rule_set.current_version()
    assert fields["judge_log"]["v"] == 2
    assert fields["judge_log"]["inputs"] == log["inputs"]
    assert fields["judge_log"]["earned"] == {"score": fields["score"], "time_seconds": 120}
    assert fields["judge_log"]["breakdown"]
    assert fields["time_seconds"] == 120
    with pytest.raises(InvalidJudgeLog):
        service.compute_from_inputs(run, {"v": 2, "inputs": {"in_stretches": {"cp:9": {}}}})
    assert run.status == RescueRun.Status.PENDING  # nothing was written
    # an answer to a question that scores nothing is kept and does not refuse the log
    log = {"v": 2, "controls": {"ctl_1": {"run": True}}, "clock": {"seconds": 60}}
    assert service.compute_from_inputs(run, log)["judge_log"]["controls"] == log["controls"]


A_TILE_RULE_ON_A_LIST_FIELD_REACHES_THE_ROWS_OF_A_TILE_THE_JUDGE_ENTERED_CASES = [(1, 3), (0, 0)]


def _a_tile_rule_on_a_list_field_reaches_the_rows_of_a_tile_the_judge_entered(visits, expect):
    layout = layout_of(MAZE)
    blue = {"is": {"map": "kind"}, "value": "blue"}
    layout["score_rules"] = [
        {"id": "a", "if": blue, "op": "add", "input": "in_blue", "field": "visits", "n": 2}
        | {"scope": "tile"}
    ]
    inputs = {"in_blue": {"blue@1,0,0#0": {"visits": visits}}}  # 0: entered, then taken back
    values = build_values(layout, MAZE, maze_map(("blue", 1, 0, 0)), inputs)
    assert values["in_blue"] == [{"visits": expect}]


def _with_exit_gate(graph):
    """The Entry graph as it was: the last stretch counts only with the exit tick."""
    gated = copy.deepcopy(graph)
    gated["nodes"] += [
        {"id": "zero", "type": "number", "settings": {"value": "0"}},
        {"id": "gate", "type": "if", "settings": {}},
    ]
    wire = next(e for e in gated["links"] if e["from"]["node"] == "t_last.out")
    total, wire["to"] = wire["to"], {"node": "gate", "port": "then"}
    gated["links"] += [
        {"id": "g1", "from": {"node": "zero", "port": "value"}, "type": "number"}
        | {"to": {"node": "gate", "port": "else"}},
        {"id": "g2", "from": {"node": "in_exit", "port": "value"}, "type": "yesno"}
        | {"to": {"node": "gate", "port": "condition"}},
        {"id": "g3", "from": {"node": "gate", "port": "out"}, "to": total, "type": "number"},
    ]
    return gated


def _entry_counts_the_last_stretch_without_a_zone_and_scores_a_zone_map_as_before():
    def total(graph, doc, inputs, controls=None):
        values = build_values(layout_of(ENTRY), graph, doc, inputs, controls=controls, entry=True)
        return evaluate(graph, values).score

    checkpoint = {(1, 0): {"checkpoint": True}}
    flat = line_doc(["h* h h h"], checkpoint)
    yes = {"finished": {"last": True}}
    assert total(ENTRY, flat, {}, yes) > total(ENTRY, flat, {})
    zoned = line_doc(["h* h h h"], checkpoint | {(0, 0): {"zone_entrance": "south"}})
    for exit_ in (False, True):
        inputs = {"in_exit": exit_}
        assert total(ENTRY, zoned, inputs) == total(_with_exit_gate(ENTRY), zoned, inputs)


def _a_zone_door_the_route_drives_over_twice_gives_one_row():
    doc = line_doc(
        ["h* h h h"], {(0, 0): {"zone_entrance": "south"}, (2, 0): {"zone_exit": "south"}}
    )
    placed = Placed("line", doc, {})
    item = {"input": "out", "type": "zone_exit", "count": 1}
    placed._path = [{"key": "2,0,0", "items": [{**item, "direction": d}]} for d in (1, 2)]
    assert [r["id"] for r in placed.of_input("out")] == ["zone_exit@2,0,0#1"]


def test_the_last_stretch_and_the_exit_count_only_what_the_judge_answered():
    for case in A_LINE_STRETCH_COUNTS_ITS_TILES_ONLY_WHEN_THE_JUDGE_SAID_IT_WAS_REACHED_CASES:
        _a_line_stretch_counts_its_tiles_only_when_the_judge_said_it_was_reached(*case)
    for case in REACHED_THE_END_COUNTS_THE_LAST_STRETCH_ONLY_ON_A_MAP_WITHOUT_A_ZONE_CASES:
        _reached_the_end_counts_the_last_stretch_only_on_a_map_without_a_zone(*case)
    _an_exit_tick_not_bound_as_the_exit_counts_when_the_zone_exit_type_links_it()
    _an_unanswered_stretch_scores_nothing_although_the_field_wants_one_tile_at_least()
    _an_empty_path_gives_the_last_stretch_no_tiles_not_minus_one()
    _entry_counts_the_last_stretch_without_a_zone_and_scores_a_zone_map_as_before()
    _a_zone_door_the_route_drives_over_twice_gives_one_row()


def test_score_rules_read_the_map_the_run_and_the_answers():
    _an_at_least_rule_raises_the_entry_to_its_number_and_never_lowers_it()
    _a_score_rule_reads_the_stretch_that_holds_the_zone_and_the_answer_of_its_row()
    _a_score_rule_reads_the_clock_the_time_left_and_a_run_scoped_answer()
    _a_score_rule_reads_the_round_number_from_the_round_name_in_a_run_row_and_a_tile_row()
    _a_tile_rule_reads_the_tile_kind_and_the_tiles_the_judge_entered_rows_for()
    for case in A_TILE_RULE_ON_A_LIST_FIELD_REACHES_THE_ROWS_OF_A_TILE_THE_JUDGE_ENTERED_CASES:
        _a_tile_rule_on_a_list_field_reaches_the_rows_of_a_tile_the_judge_entered(*case)
