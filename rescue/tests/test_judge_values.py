"""Judge input to run values: each row source, map and judge fields, limits, the element types an
organizer adds, the controls' rules, and parity with the old adapters (the oracle until they go)."""

import copy
import json
import random
from types import SimpleNamespace

import pytest

from core.rule_graph.evaluate import evaluate
from rescue.elements.seeds import seed_types
from rescue.judge.values import build_values
from rescue.maps import format as map_format
from rescue.maps import grid, legacy_editor, line_route
from rescue.maps import model as map_model
from rescue.models import RescueRun
from rescue.rules import library, service
from rescue.rules.adapters import line, maze, simulation
from rescue.rules.adapters.binds import inputs_by_binds
from rescue.rules.models import RescueRuleSet
from rescue.run_writes import InvalidJudgeLog
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.graph_builder import GraphBuilder
from rescue.tests.line_map_helpers import (
    DESIGNS,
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
LINE, ENTRY = ENTRIES["Rescue Line 2026"], ENTRIES["Rescue Line Entry 2026"]
MAZE, SIM = ENTRIES["Rescue Maze 2026"], ENTRIES["Rescue Simulation 2026"]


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
    )
    assert values["in_stretches"] == [{"tiles": 1, "lop": 0}, {"tiles": 3, "lop": 2}]
    assert values["list1"] == [{"tiles": 0, "lop": 1}]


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
        (LINE, line_map(), {}, 301),  # past the Time limit (300)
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


def test_a_control_that_fills_a_tick_field_sets_it_from_its_value():
    layout = layout_of(ENTRY)
    layout["controls"] = {
        "reached": {**REACHED, "fills": {"input": "in_stretches", "field": "reached"}}
    }
    values = build_values(
        layout, ENTRY, line_map(), {}, controls={"reached": {"cp:1": True, "cp:2": False}}
    )
    assert [r["reached"] for r in values["in_stretches"]] == [True, False]


def test_a_control_the_layout_does_not_have_is_refused():
    with pytest.raises(InvalidJudgeLog):
        build_values(layout_of(LINE), LINE, line_map(), {}, controls={"nope": {"cp:1": True}})


# --- parity with the old adapters ------------------------------------------------------------


def line_definition(rng, entry):
    """A random Line map: 3-9 straight tiles with random items and checkpoints, ending at the goal
    or at a dead end (then every tile is driven over again, the other way)."""
    count = rng.randint(3, 9)
    designs, elements, row = {}, {}, []
    for x in range(count):
        counts = (rng.choice([0, 0, 1]), rng.choice([0, 0, 1, 2]), rng.choice([0, 0, 1]))
        name = "s{}{}{}".format(*counts)  # a design is its counts
        designs[name] = {
            **DESIGNS["h"],
            "links": [
                {"input": f"in_{kind}", "count": n}
                for kind, n in zip(("gap", "intersection", "seesaw"), counts, strict=True)
                if n
            ],
        }
        things = {
            "obstacle": rng.choice([0, 0, 1, 2]),
            "speedbump": rng.choice([0, 0, 1, 2]),
            "ramp": rng.random() < 0.3 or 0,
            "checkpoint": rng.random() < 0.25 or 0,
        }
        elements[x, 0] = {t: n for t, n in things.items() if n}
        row.append(name + ("*" if x == 0 else ""))
    row.append(rng.choice(["dead_w", "goal"]))
    # an evacuation zone below the course: the row under it, walled off, the entrance on the
    # start tile above its first cell
    elements[0, 0] = {**elements.get((0, 0), {}), "zone_entrance": "south"}
    below = ["."] * len(row)
    walls = [(x, 1, "north") for x in range(1, len(row))]
    doc = line_doc([" ".join(row), " ".join(below)], elements, walls=walls, extra_designs=designs)
    doc["victims"] = {"live": rng.randint(0, 3), "dead": rng.randint(0, 2)}
    return doc


def line_run(rng, definition, entry, graph):
    """A random Line payload for the old adapter and the same run as v2 inputs."""
    path = line.build_line_path_tiles(definition, entry_rules=entry)
    passages = definition["route"]["passages"]
    visit_of = {
        p["n"]: (grid.tile_key(p["tile"]), d)
        for p, d in zip(passages, line_route.directions(passages), strict=True)
    }
    row_of = {  # the item names of the old path and the rows of the new one
        step["index"]: {it["item"]: it for it in step["items"]}
        for step in map_model.line_path(definition, entry=entry)
    }
    done = {
        str(step["index"]): [it["item"] for it in step["items"] if rng.random() < 0.5]
        for step in path
    }
    done = {k: v for k, v in done.items() if v}
    sections = line.checkpoint_count(path) + 1
    lops = [rng.choice([0, 0, 1, 2, 5]) for _ in range(sections)]
    live, dead = definition["victims"]["live"], definition["victims"]["dead"]
    order = [{"victimType": "LIVE", "zoneType": rng.choice(["RED", "GREEN"])} for _ in range(live)]
    order += [{"victimType": "DEAD", "zoneType": rng.choice(["RED", "GREEN"])} for _ in range(dead)]
    rng.shuffle(order)
    order = order[: rng.randint(0, len(order))]
    payload = {
        "tiles": done,
        "LoPs": lops,
        "rescueOrder": order,
        "exitBonus": rng.random() < 0.5,
        "showedUp": rng.random() < 0.5,
    }

    inputs = {}
    for position, names in done.items():
        key, visit = visit_of[int(position)]
        for name in names:
            if name != "checkpoint":
                item = row_of[int(position)][name]
                inputs.setdefault(item["input"], {})[
                    f"{item['type'] or item['input']}@{key}#{visit}"
                ] = True
    reached, last = {}, 0
    for step in path:
        for it in step["items"]:
            if it["item"] == "checkpoint":
                last += 1
                reached[f"cp:{last}"] = "checkpoint" in done.get(str(step["index"]), ())
    stretch_fields = {
        f["key"]
        for n in graph["nodes"]
        if n["id"] == "in_stretches"
        for f in n["settings"]["fields"]
    }
    inputs["in_stretches"] = {
        f"cp:{n}": {
            "lop": lops[n - 1],
            **({"reached": reached[f"cp:{n}"]} if "reached" in stretch_fields else {}),
        }
        for n in range(1, sections)
    }
    inputs["in_last" if entry else "list1"] = {"last": {"lop": lops[-1]}}
    zone = entry
    inputs["in_order"] = [
        {"kind": o["victimType"].lower(), **({"zone": o["zoneType"].lower()} if zone else {})}
        for o in order
    ]
    inputs["in_exit"] = payload["exitBonus"]
    if entry:
        inputs["in_showed"] = payload["showedUp"]
    return payload, inputs


def same_result(graph, old_values, new_values, scores):
    old, new = evaluate(graph, old_values), evaluate(graph, new_values)
    assert (new.score, new.raw_score, new.breakdown) == (old.score, old.raw_score, old.breakdown)
    scores.add(new.score)


SEEDS = range(24)  # the default run; the sweep runs 120 (each seed is ~25 ms)


def _line_oracle(name, seeds):
    graph = ENTRIES[name]
    entry = "Entry" in name
    oracle = copy.deepcopy(graph)
    for node in oracle["nodes"]:
        if (
            node["id"] == "list1"
        ):  # unbound in the bundled graph; the starter feeds it the last stretch
            node["binds"] = "line.last_stretch"
    layout = layout_of(graph)
    scores = set()
    for seed in seeds:
        rng = random.Random(seed)
        definition = line_definition(rng, entry)
        payload, inputs = line_run(rng, definition, entry, graph)
        old, _ = line.observe(SimpleNamespace(definition=definition), payload, entry=entry)
        new = build_values(layout, graph, definition, inputs, entry=entry)
        same_result(oracle, inputs_by_binds(oracle, old), new, scores)
    assert len(scores) > len(seeds) // 6  # the runs differ: the comparison is not vacuous


def test_the_evacuation_stretch_counts_no_lack_of_progress_on_a_map_without_a_zone():
    doc = SimpleNamespace(definition=line_doc(["h* h"]))
    old, _ = line.observe(doc, {"LoPs": [4]})
    assert (old["line.lops_evac"], old["line.lops_total"]) == (0, 4)


@pytest.mark.parametrize("name", ["Rescue Line 2026", "Rescue Line Entry 2026"])
def test_line_values_score_as_the_old_adapter_does(name):
    """24 random maps and runs, each scored by both paths through the real graph."""
    _line_oracle(name, SEEDS)


@pytest.mark.sweep
@pytest.mark.parametrize("name", ["Rescue Line 2026", "Rescue Line Entry 2026"])
def test_line_values_score_as_the_old_adapter_does_on_120_runs(name):
    _line_oracle(name, range(120))


def maze_definition(rng):
    placed = []
    for x in range(3):
        for y in range(2):
            kind = rng.random()
            if kind < 0.25:
                placed.append(
                    (rng.choice(["checkpoint", "speedbump", "ramp", "blue", "black"]), x, y, 0)
                )
            elif kind < 0.7:
                for edge in rng.sample(["north", "east", "south", "west"], rng.randint(1, 3)):
                    marker = rng.choice(["phi", "psi", "omega", "cognitive"])
                    attrs = (
                        {"rings": [rng.choice("KRYGB") for _ in range(5)]}
                        if marker == "cognitive"
                        else {}
                    )
                    placed.append((marker, x, y, 0, edge, attrs))
    walls = set()
    for _ in range(rng.randint(2, 10)):
        x, y = rng.choice([0, 1, 2, 3]), rng.choice([0, 1])
        if 0 < x < 3:  # the border is implicit
            walls.add((x, y, 0, "west"))
    return maze_document(size=(3, 2, 1), walls=sorted(walls), placed=placed)


def own(key):
    """The document's tile key of an editor cell key."""
    x, y, z = (int(part) for part in key.split(","))
    return f"{(x - 1) // 2},{(y - 1) // 2},{z}"


def maze_run(rng, definition):
    payload, inputs = {"tiles": {}}, {}
    for key, cell in definition["cells"].items():
        if not cell.get("isTile"):
            continue
        t = cell["tile"]
        events = payload["tiles"].setdefault(key, {})
        for flag, node in (
            ("checkpoint", "in_checkpoint"),
            ("speedbump", "in_speedbump"),
            ("ramp", "in_ramp"),
            ("steps", "in_steps"),
        ):
            if t.get(flag):
                events[f"scored_{flag}"] = rng.random() < 0.5
                kind = "stair" if flag == "steps" else flag  # the library's id for it
                inputs.setdefault(node, {})[f"{kind}@{own(key)}#0"] = events[f"scored_{flag}"]
        if t.get("blue"):
            events["blue_visits"] = rng.randint(0, 3)
            inputs.setdefault("in_blue", {})[f"blue@{own(key)}#0"] = {
                "visits": events["blue_visits"]
            }
        for edge, marker in (t.get("victims") or {}).items():
            if marker == "None":
                continue
            scored, kits = rng.random() < 0.6, rng.randint(0, 3)
            events.setdefault("scored_victims", {})[edge] = scored
            events.setdefault("rescue_kits", {})[edge] = kits
            side = legacy_editor.SIDE[edge]
            inputs.setdefault("in_victims", {})[f"{marker}@{own(key)}#{side}"] = {
                "scored": scored,
                "kits": kits,
            }
    payload |= {
        "LoPs": rng.randint(0, 4),
        "misidentification": rng.randint(0, 3),
        "exitBonus": rng.random() < 0.5,
    }
    inputs |= {
        "in_lop": payload["LoPs"],
        "in_misid": payload["misidentification"],
        "in_exit": payload["exitBonus"],
    }
    return payload, inputs


def _maze_oracle(seeds):
    layout = layout_of(MAZE)
    scores = set()
    for seed in seeds:
        rng = random.Random(seed)
        definition = maze_definition(rng)
        payload, inputs = maze_run(rng, legacy_editor.to_editor(definition))
        old, _ = maze.observe(SimpleNamespace(definition=definition), payload)
        new = build_values(layout, MAZE, definition, inputs)
        same_result(MAZE, inputs_by_binds(MAZE, old), new, scores)
    assert len(scores) > len(seeds) // 6  # the runs differ: the comparison is not vacuous


def test_maze_values_score_as_the_old_adapter_does():
    """24 random mazes and runs, each scored by both paths through the real graph."""
    _maze_oracle(SEEDS)


@pytest.mark.sweep
def test_maze_values_score_as_the_old_adapter_does_on_120_runs():
    _maze_oracle(range(120))


@pytest.mark.sweep
def test_simulation_values_score_as_the_old_adapter_does():
    layout = layout_of(SIM)
    scores = set()
    for seed in range(120):
        rng = random.Random(seed)
        score, minutes, seconds = rng.randint(-1000, 900), rng.randint(0, 9), rng.randint(0, 59)
        old, _ = simulation.observe(None, {"score": score, "minutes": minutes, "seconds": seconds})
        clock = min(minutes * 60 + seconds, 600)
        new = build_values(layout, SIM, None, {"in_score": score}, clock=clock)
        same_result(SIM, inputs_by_binds(SIM, old), new, scores)
    assert len(scores) > 20  # the runs differ: the comparison is not vacuous


def _own(league, type_id, own_id, link=True):
    """A host's own copy of a seed type: another id, the same link (or none: map only)."""
    return {**seed_types(league)[type_id], "id": own_id, **({} if link else {"link": None})}


def test_a_line_type_scores_by_its_link_whatever_its_id_as_the_builder_counts_it():
    definition = line_doc(
        ["h* h"],
        {(0, 0): {"obstacle": 1, "obstacle-2": 2, "speedbump-2": 3, "sign": 1}},
        extra_types=[
            _own("line", "obstacle", "obstacle-2"),
            _own("line", "speedbump", "speedbump-2"),
            _own("line", "obstacle", "sign", link=False),
        ],
    )
    (first, _) = line.build_line_path_tiles(definition)
    assert first["items"] == [{"item": "obstacle", "count": 3}, {"item": "speedbump", "count": 1}]
    old, _ = line.observe(
        SimpleNamespace(definition=definition), {"tiles": {"0": ["obstacle", "speedbump"]}}
    )
    built = build_values(layout_of(LINE), LINE, definition, {})
    for kind, rows in (("obstacle", 3), ("speedbump", 1)):
        assert old[f"line.items.{kind}"] == [{"done": True}] * rows
        assert len(built[f"in_{kind}"]) == rows


def test_a_maze_type_scores_by_its_link_whatever_its_id_and_an_unlinked_wall_type_is_no_victim():
    types = [
        *seed_types("maze").values(),
        _own("maze", "speedbump", "speedbump-2"),
        _own("maze", "blue", "blue-2"),
        _own("maze", "phi", "exit-sign", link=False),
    ]
    definition = maze_document(
        placed=[
            ("speedbump", 1, 0, 0),
            ("speedbump-2", 1, 0, 0),
            ("blue-2", 2, 0, 0),
            ("exit-sign", 1, 0, 0, "north"),
            ("phi", 2, 0, 0, "north"),
        ],
        types=types,
    )
    payload = {"tiles": {"3,1,0": {"scored_speedbump": True}, "5,1,0": {"blue_visits": 2}}}
    old, _ = maze.observe(SimpleNamespace(definition=definition), payload)
    assert old["maze.items.speedbump"] == [{"done": True}] * 2
    assert old["maze.blue"] == [{"visits": 2}]
    assert [row["state"] for row in old["maze.victims"]] == ["harmed"]
    built = build_values(layout_of(MAZE), MAZE, definition, {})
    assert [len(built[i]) for i in ("in_speedbump", "in_blue", "in_victims")] == [2, 1, 1]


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
    # the old path scores the same run alike (the oracle graph feeds the last stretch too)
    oracle = copy.deepcopy(rule_set.definition)
    next(n for n in oracle["nodes"] if n["id"] == "list1")["binds"] = "line.last_stretch"
    payload = {"LoPs": [1, 0, 0], "exitBonus": True}
    assert service.compute(run, payload, oracle)["score"] == fields["score"]
    with pytest.raises(InvalidJudgeLog):
        service.compute_from_inputs(run, {"v": 2, "inputs": {"in_stretches": {"cp:9": {}}}})
    assert run.status == RescueRun.Status.PENDING  # nothing was written
