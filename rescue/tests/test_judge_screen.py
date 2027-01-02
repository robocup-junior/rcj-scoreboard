"""The judge screen: its format, linking by id, the To dos, a stage's own copy of a library template."""

import json

import pytest

from core.setup.copy_tournament import copy_setup
from core.tests.factories import TournamentFactory
from rescue.elements import copies
from rescue.judge import bundle, flows, layouts, screen, tiles
from rescue.judge.models import RescueJudgeScreen, RescueJudgeScreenTemplate
from rescue.judge.values import build_values
from rescue.league_provisioning import provision_rescue_league
from rescue.models import RescueElementType, RescueRun
from rescue.rules import library
from rescue.rules.layout.model import effective
from rescue.rules.layout.starter import starter
from rescue.rules.service import NoRuleSet, rule_set_for, time_limit
from rescue.run_writes import set_no_show
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.judge_designer_helpers import LOOP_SCREENS
from rescue.tests.views_helpers import _map_with_two_checkpoints, _rescue_league, _run_stage

pytestmark = pytest.mark.usefixtures("loop_screens")

RULES = {
    e["name"]: e["definition"]
    for e in json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
}
LINE = RULES["Rescue Line 2027"]
TEMPLATES = {
    e["name"]: e["layout"]
    for e in json.loads(LOOP_SCREENS.read_text(encoding="utf-8"))["templates"]
}
TYPES = {i: {"id": i, "link": {"input": f"in_{i}"}} for i in ("speedbump", "ramp", "obstacle")}


def targets(graph=LINE, types=TYPES):
    return screen.Targets.of(graph, starter(graph), types)


def line_screen():
    return screen.read(TEMPLATES["Rescue Line 2027"])


def block(layout, ident):
    return next(b for b in layout["blocks"] if b["id"] == ident)


def tile(layout, ref, device="land", page="scoring"):
    return next(t for t in layout["layouts"][page][device] if t["ref"] == ref)


V1_LINE = {
    "format": "rcj-judge-screen",
    "version": 1,
    "pages": {
        "start": {"sections": [{"id": "st_extra", "name": "Extra checks", "show": "always"}]},
        "scoring": {
            "sections": [
                {"id": "sc_stretch", "name": "Every stretch", "show": "always"},
                {"id": "sc_last", "name": "Last stretch and evacuation zone", "show": "last_round"},
                {"id": "sc_mine", "name": "Mine", "show": "always"},
            ]
        },
        "review": {"sections": []},
    },
    "chips": [{"id": "ramp", "label": "Ramp", "link": None}],
    "elements": [
        {
            "id": "lop",
            "page": "scoring",
            "section": "sc_stretch",
            "kind": "counter",
            "label": "LoP",
        },
        {"id": "yn", "page": "scoring", "section": "sc_stretch", "kind": "yesno", "label": "Yes?"},
        {
            "id": "exit",
            "page": "scoring",
            "section": "sc_last",
            "kind": "checkbox",
            "label": "Exit",
        },
        {
            "id": "mine",
            "page": "scoring",
            "section": "sc_mine",
            "kind": "counter",
            "label": "Mine",
            "link": {"input": "in_stretches", "field": "lop"},  # a field of a round list: per round
        },
    ],
}


def v2_line(**more):
    """The bundled Line screen as a version 2 document: groups with ``repeat`` and ``show``."""
    layout = screen.read(TEMPLATES["Rescue Line 2027"])
    layout = {k: v for k, v in layout.items() if k != "flows"} | {"version": 2}
    layout["groups"] = [
        {**layout["groups"][0], "repeat": "stretch", "show": "always"},
        {**layout["groups"][1], "repeat": "once", "show": "last_round"},
    ]
    return layout | more


def _scoring(layout, device="land"):
    return {t["ref"]: t for t in layout["layouts"]["scoring"][device]}


TEAM_TILES = ("f:st_name", "f:st_inspection", "f:st_team_photo", "f:st_robot_photo")


def test_older_versions_of_a_screen_are_read_as_version_4():
    layout = screen.read(V1_LINE)
    assert layout["version"] == 4 and "elements" not in layout and "pages" not in layout
    assert "chips" not in layout  # the map chips of the old format are ignored
    assert [b["id"] for b in layout["blocks"]] == ["lop", "yn", "exit", "mine"]
    groups = {g["id"]: g for g in layout["groups"]}
    assert list(groups) == ["sc_stretch", "sc_last", "sc_mine"]  # the empty start section is gone
    assert groups["sc_stretch"] == {
        "id": "sc_stretch",
        "label": "Stretch",
        "members": ["lop", "yn"],
    }  # no repeat and no show: the Run flow says
    assert [flows.repeat_of(layout, g) for g in groups] == ["stretch", "once", "stretch"]
    assert screen.read(layout) == layout  # reading what we wrote changes nothing
    assert screen.layout_hash(V1_LINE) == screen.layout_hash(layout)
    for device in (
        "land",
        "port",
        "phone",
    ):  # every group is somewhere, nothing overlaps (read checks)
        assert {"g:sc_stretch", "g:sc_last"} <= {
            t["ref"] for t in layout["layouts"]["scoring"][device]
        }

    # version 3: the arrangement is in grid cells
    doc = {**TEMPLATES["Rescue Maze 2027"], "version": 3}
    doc["layouts"] = layouts.default_cells({**doc, "repeats": flows.repeats(doc)})
    assert tile(doc, "f:sc_clock", "land")["x"] == 8  # the grid's cell
    read = screen.read(doc, league="maze")
    assert read["version"] == 4
    clock = tile(read, "f:sc_clock")
    assert (clock["x"], clock["y"], clock["w"], clock["h"]) == (683, 0, 333, 120)
    phone = tile(read, "f:sc_clock", "phone")
    assert (phone["x"], phone["w"]) == (0, 382)  # a phone's cells are as wide as its own screen
    for arrangement in (a for devices in read["layouts"].values() for a in devices.values()):
        assert not any(tiles.overlap(a, b) for a in arrangement for b in arrangement if a is not b)


def test_a_version_2_screen_gets_its_run_flow_and_the_flows_of_its_controls_rules():
    controls = starter(LINE)["controls"] | {
        "reached": {
            "label": "Checkpoint reached",
            "kind": "yesno",
            "per": "round",
            "when": [
                {"is": True, "do": [{"op": "advance"}]},
                {
                    "is": False,
                    "do": [{"op": "at_least", "input": "in_stretches", "field": "lop", "value": 3}],
                },
            ],
        }
    }
    layout = screen.read(v2_line(), controls)
    assert flows.repeat_of(layout, "sc_stretch") == "stretch"
    assert flows.repeat_of(layout, "sc_last") == "once"  # last_round: still drawn once, when it is
    last = [n for n in layout["flows"]["run"]["nodes"] if n.get("key") == "r_last"]
    assert last  # "this is the last stretch" gates the evacuation zone
    rules = layout["flows"]["sc_stretch"]
    done = [n["do"] for n in rules["nodes"] if n["type"] == "act"]
    assert done == ["advance", "raise"]
    raised = next(n for n in rules["nodes"] if n["type"] == "act" and n["do"] == "raise")
    assert (raised["tgt"], raised["scope"], raised["n"]) == ("i:in_stretches.lop", "stretch", 3)
    assert flows.per_of(layout, "reached") == "round"
    assert screen.read(v2_line())["flows"]["sc_stretch"] == {
        "nodes": [],
        "links": [],
    }  # no rules known

    # a control whose block is in no group adds to the Run flow without replacing it
    controls = {
        "solo": {
            "label": "Solo",
            "kind": "yesno",
            "per": "run",
            "when": [{"is": True, "do": [{"op": "add", "input": "in_exit", "n": 5}]}],
        }
    }
    doc = v2_line()
    doc["blocks"] = [
        *doc["blocks"],
        {
            "id": "solo",
            "kind": "yesno",
            "label": "Solo",
            "enter": "buttons",
            "link": {"control": "solo"},
        },
    ]
    doc["layouts"]["scoring"]["land"].append(
        {"ref": "b:solo", "x": 683, "y": 576, "w": 248, "h": 120}
    )
    layout = screen.read(doc, controls)
    run = layout["flows"]["run"]
    assert flows.repeats(layout) == {
        "sc_stretch": "stretch",
        "sc_last": "once",
    }  # the loops are still there
    assert {n["id"] for n in run["nodes"]} >= {"r1", "r2", "n1", "n2", "n3"}
    assert len({n["id"] for n in run["nodes"]}) == len(run["nodes"])
    added = next(n for n in run["nodes"] if n["type"] == "act" and n["do"] == "add")
    assert (added["tgt"], added["scope"], added["n"]) == ("i:in_exit", "run", 5)
    assert added["y"] > max(n["y"] for n in run["nodes"] if n["id"].startswith("r"))

    # a mirror of a score rule in a question's old format is no rule: the flows have it
    controls = starter(LINE)["controls"] | {
        "reached": {
            "label": "Checkpoint reached",
            "kind": "yesno",
            "per": "round",
            "when": [
                {"is": True, "do": [{"op": "advance"}]},
                {
                    "is": False,
                    "mirror": True,  # written from a score rule: the flows already have it
                    "do": [{"op": "add", "input": "in_stretches", "field": "lop", "n": 1}],
                },
            ],
        }
    }
    layout = screen.read(v2_line(), controls)
    acts = [n["do"] for n in layout["flows"]["sc_stretch"]["nodes"] if n["type"] == "act"]
    assert acts == ["advance"]


def test_an_arrangement_blocks_or_groups_that_do_not_hold_together_are_refused_with_a_sentence():
    arrangements = [
        (lambda t, layout: tile(layout, "f:sc_runctl").update(x=0, y=0), "overlap"),
        (lambda t, _: t.update(x=900), "outside the screen"),
        (lambda t, _: t.update(w=100), "can be 248 to 1016 px wide"),
        (lambda t, _: t.update(ref="f:nope"), "does not belong"),
        (lambda t, _: t.update(ref="f:sc_map"), "placed twice"),
        (lambda t, layout: layout["layouts"]["scoring"]["land"].remove(t), "missing the tile"),
        (lambda t, layout: layout["layouts"]["scoring"].pop("land"), "no arrangement"),
        (
            lambda t, layout: tile(layout, "g:sc_stretch").update(h=40),
            "56 to 760 px tall",  # a group's real least height depends on its width: the designer measures it
        ),
        (
            lambda t, layout: layout["layouts"]["scoring"]["land"].append(
                {"ref": "b:in_exit", "x": 0, "y": 700, "w": 328, "h": 56}
            ),
            "is in a group",
        ),
    ]
    documents = [
        (lambda s: s["groups"][1]["members"].append("in_exit"), "in two groups"),
        (lambda s: s["groups"][1]["members"].append("ghost"), "not a block"),
        (lambda s: s["groups"].append(dict(s["groups"][0])), "called “sc_stretch”"),
        (lambda s: s["blocks"].append(dict(s["blocks"][0])), "called “in_stretches.lop”"),
        (lambda s: s["flows"]["run"]["links"].append({"from": "r1", "to": "nope"}), "do not exist"),
        (
            lambda s: s["flows"]["run"]["nodes"].append(dict(s["flows"]["run"]["nodes"][0])),
            "two nodes",
        ),
        (lambda s: s["blocks"][0].update(start_hidden="yes"), "hidden at the start"),
        (lambda s: s["blocks"][0].update(origin="template"), "somewhere we do not know"),
        (lambda s: s["blocks"][0].update(kind="bogus"), "kind we do not know"),
        (lambda s: s.update(version=5), "version 5"),
        (
            lambda s: s["blocks"].extend({"id": f"x{i}", "kind": "text"} for i in range(300)),
            "too many blocks",
        ),
        (
            lambda s: s["layouts"]["scoring"]["land"].extend([{}] * 600),
            "too many tiles",
        ),
        (
            lambda s: s["flows"]["run"]["nodes"].append(
                {"id": "bad", "type": "src", "key": ["answer"]}
            ),
            "is malformed",
        ),
        (
            lambda s: s["flows"]["run"]["links"].append({"from": ["a"], "to": "b"}),
            "nodes that do not exist",
        ),
    ]
    for change, said in arrangements:
        layout = line_screen()
        first = tile(layout, "f:sc_clock")  # its neighbours: the map and the groups
        change(first, layout)
        with pytest.raises(screen.ScreenFormatError, match=said):
            screen.read(layout)
    for change, said in documents:
        layout = line_screen()
        change(layout)
        with pytest.raises(screen.ScreenFormatError, match=said):
            screen.read(layout)


def test_the_default_arrangement_never_overlaps_or_leaves_the_grid_whatever_the_screen_holds():
    crowd = {
        "blocks": [
            {"id": f"b{i}", "kind": ("list", "counter", "checkbox", "text", "yesno")[i % 5]}
            for i in range(60)
        ],
        "groups": [
            {"id": f"g{i}", "members": [f"b{i}", f"b{i + 20}"], "repeat": "stretch"}
            for i in range(10)
        ],
    }
    screens = [*(screen.read(t) for t in TEMPLATES.values()), crowd, {"blocks": [], "groups": []}]
    for doc in screens:
        arranged = layouts.default_layouts(doc)
        assert tiles.problem(arranged, doc["blocks"], doc["groups"]) is None
    # no room is no tile: the rest of the screen is still whole
    some = layouts.default_layouts(crowd)["scoring"]["phone"]
    assert (
        0
        < len([t for t in some if t["ref"][0] != "f"])
        < len(crowd["blocks"]) + len(crowd["groups"])
    )


def test_the_stretches_tile_of_a_line_screen_is_added_when_read_and_cannot_be_left_out():
    # a missing one is added where it is free, and nothing else moves
    """Below the clock when that is free, else the first free spot; every tile that is there stays as it is."""
    old = line_screen()
    for devices in old["layouts"]["scoring"].values():
        devices[:] = [t for t in devices if t["ref"] != "f:sc_stretches"]
    before = {d: [dict(t) for t in a] for d, a in old["layouts"]["scoring"].items()}
    read = screen.read(old, league="line")
    for device, arrangement in before.items():
        tiles_now = {t["ref"]: t for t in read["layouts"]["scoring"][device]}
        assert all(tiles_now[t["ref"]] == t for t in arrangement)
        clock, strip = tiles_now["f:sc_clock"], tiles_now["f:sc_stretches"]
        assert not any(tiles.overlap(strip, t) for r, t in tiles_now.items() if r != strip["ref"])
        if device == "land":  # the template's landscape leaves the place below the clock free
            assert (strip["x"], strip["y"]) == (clock["x"], clock["y"] + clock["h"] + tiles.GAP)
    assert screen.read(read, league="line") == read  # reading it again changes nothing

    # placed independently of the clock; neither can be left out
    moved = line_screen()
    clock, strip = _scoring(moved)["f:sc_clock"], _scoring(moved)["f:sc_stretches"]
    clock.update(y=8, h=152, w=248)
    strip.update(x=680, y=456, w=248, h=64)
    read = _scoring(screen.read(moved, league="line"))
    assert (read["f:sc_clock"], read["f:sc_stretches"]) == (
        clock,
        strip,
    )  # read moves and resizes nothing

    without_clock = line_screen()
    without_clock["layouts"]["scoring"]["land"].remove(_scoring(without_clock)["f:sc_clock"])
    with pytest.raises(screen.ScreenFormatError, match="missing the tile"):
        screen.read(without_clock, league="line")
    without_strip = line_screen()
    without_strip["layouts"]["scoring"]["land"].remove(_scoring(without_strip)["f:sc_stretches"])
    assert "f:sc_stretches" in _scoring(screen.read(without_strip, league="line"))  # put back

    # the league type decides, not the Run flow
    """A Line stage whose Run flow has lost its loop keeps the tile (even one made without it); a Maze screen has none."""
    loopless = line_screen()
    loopless["flows"]["run"]["nodes"] = [
        n for n in loopless["flows"]["run"]["nodes"] if n["type"] != "loop"
    ]
    loopless["flows"]["run"]["links"] = []
    for devices in loopless["layouts"]["scoring"].values():
        devices[:] = [t for t in devices if t["ref"] != "f:sc_stretches"]
    assert "f:sc_stretches" in _scoring(screen.read(loopless, league="line"))
    assert "f:sc_stretches" not in _scoring(screen.read(line_screen(), league="maze"))


def test_the_start_page_reads_the_old_check_tile_as_four_and_keeps_the_team_tiles_in_place():
    old = {"land": (0, 0, 672, 696), "port": (0, 320, 760, 696), "phone": (0, 512, 382, 696)}
    layout = line_screen()
    for device, (x, y, w, h) in old.items():
        arr = layout["layouts"]["start"][device]
        arr[:] = [t for t in arr if t["ref"] not in TEAM_TILES]
        arr.append({"ref": "f:st_checks", "x": x, "y": y, "w": w, "h": h})
    read = screen.read(layout)  # reading checks overlap and limits
    for device, (x, y, w, h) in old.items():
        new = [t for t in read["layouts"]["start"][device] if t["ref"] in TEAM_TILES]
        assert sorted(t["ref"] for t in new) == sorted(TEAM_TILES)
        assert all(
            x <= t["x"] and t["x"] + t["w"] <= x + w and y <= t["y"] and t["y"] + t["h"] <= y + h
            for t in new
        )
    assert screen.read(read) == read

    for ref in TEAM_TILES:  # the name and the inspection cannot be removed, the photos can
        layout = line_screen()
        for arr in layout["layouts"]["start"].values():
            arr[:] = [t for t in arr if t["ref"] != ref]
        if ref in ("f:st_name", "f:st_inspection"):
            with pytest.raises(screen.ScreenFormatError, match="cannot be removed"):
                screen.read(layout)
        else:
            assert ref not in [t["ref"] for t in screen.read(layout)["layouts"]["start"]["land"]]


def test_blocks_are_linked_by_id_or_element_type_and_links_that_do_not_fit_are_dropped():
    old = json.loads(json.dumps(LINE).replace('"list1"', '"in_last"'))  # pre 2026-12-09 name
    lop = screen.link_by_id("list1.lop", "counter", targets(old))
    assert lop == {"input": "in_last", "field": "lop"}
    layout = line_screen()
    assert all(b["link"] is None for b in layout["blocks"])  # a template links nothing
    linked = screen.link(layout, targets())
    links = {b["id"]: b["link"] for b in linked["blocks"]}
    assert links["in_stretches.lop"] == {"input": "in_stretches", "field": "lop"}
    assert links["in_exit"] == {"input": "in_exit"}
    assert links["in_order"] == {"input": "in_order"}
    assert links["reached"] == {"control": "reached"}  # the starter's control of the rules

    # a link to something the rules no longer have, or of the wrong kind
    layout = line_screen()
    block(layout, "in_exit")["link"] = {"input": "gone"}
    block(layout, "in_stretches.lop")["link"] = {"input": "in_exit"}  # a tick under a counter
    order = block(layout, "in_order")
    order["id"] = "mine"
    order["link"] = {"input": "in_order"}  # linked by hand under another id: kept
    layout["groups"][1]["members"][0] = "mine"
    linked = {b["id"]: b["link"] for b in screen.link(layout, targets())["blocks"]}
    assert linked["in_exit"] == {"input": "in_exit"}  # dropped, then matched by its id again
    assert linked["in_stretches.lop"] == {"input": "in_stretches", "field": "lop"}
    assert linked["mine"] == {"input": "in_order"}

    # an element type's link
    flag = {"flag": {"id": "flag", "link": {"input": "in_exit"}}}
    layout = line_screen()
    block(layout, "in_exit")["id"] = "ticked"
    layout["groups"][1]["members"][1] = "ticked"
    block(layout, "ticked")["link"] = {"element_type": "flag", "input": "somewhere_else"}
    block(layout, "in_stretches.lop")["link"] = {"element_type": "flag"}  # a counter: no tick fits
    fit = targets(types=flag)
    linked = screen.link(layout, fit)
    assert block(linked, "ticked")["link"] == {"element_type": "flag"}  # stored: the type alone
    assert block(linked, "in_stretches.lop")["link"] == {"input": "in_stretches", "field": "lop"}
    judged = screen.with_inputs(linked, fit)
    assert block(judged, "ticked")["link"] == {"element_type": "flag", "input": "in_exit"}
    assert screen.used_inputs(judged, fit) >= {"in_exit"}
    assert screen.link(judged, fit) == linked  # what the judge's page gets goes back to the type
    assert not screen.fits("counter", {"element_type": "flag"}, fit)  # it fills a tick
    assert not screen.fits("checkbox", {"element_type": "ramp"}, targets())  # it fills map ticks

    # a button links to nothing, needs no link and has a tile of its own
    layout = line_screen()
    layout["blocks"].append(
        {
            "id": "danger",
            "kind": "button",
            "label": "Danger",
            "enter": "button",
            "link": {"input": "in_exit"},
        }
    )
    layout["layouts"]["scoring"]["land"].append(
        {"ref": "b:danger", "x": 683, "y": 704, "w": 248, "h": 56}
    )
    linked = screen.link(layout, targets())
    assert block(linked, "danger")["link"] is None
    assert screen.todos(linked, targets()).blocks == []  # an event: nothing to fill
    layout["layouts"]["scoring"]["land"][-1].update(w=100)
    with pytest.raises(screen.ScreenFormatError, match="px wide"):
        screen.read(layout)


def test_inputs_and_list_fields_changed_after_the_layout_was_stored_are_followed():
    stored = starter(LINE)  # what a designer Save keeps on the rule set
    graph = {**LINE, "nodes": [*LINE["nodes"], {"id": "in_bonus", "type": "count"}]}

    found = screen.Targets.of(graph, effective(graph, stored))

    assert found.what({"input": "in_bonus"}) == "number"
    stored = starter(LINE)
    ident, entry = next((i, e) for i, e in stored["inputs"].items() if e.get("rows") == "stretches")
    had = dict(entry["fields"])
    entry["fields"] = {"tiles": "map", "gone": "judge"}
    assert effective(LINE, stored)["inputs"][ident]["fields"] == had


def test_the_to_dos_name_unplaced_inputs_unlinked_blocks_and_element_types_that_feed_nothing():
    layout = screen.link(line_screen(), targets())
    found = screen.todos(layout, targets())
    assert found.inputs == [] and found.blocks == []  # a map input is tapped on the map, not placed
    assert found.sentence() == ""

    layout["blocks"] += [
        {"id": "silver", "kind": "checkbox", "label": "Silver", "enter": "checkbox", "link": None},
        {"id": "hint", "kind": "text", "label": "Say hello.", "enter": "text", "link": None},
    ]
    found = screen.todos(layout, targets())
    assert [b["id"] for b in found.blocks] == ["silver"]  # instruction text never needs a link

    # an input is used only by a block placed somewhere; map inputs and round fields are used
    layout = screen.link(line_screen(), targets())
    assert "in_exit" in screen.used_inputs(layout, targets())
    for arranged in layout["layouts"]["scoring"].values():
        arranged[:] = [t for t in arranged if t["ref"] != "g:sc_last"]
    assert "in_exit" not in screen.used_inputs(layout, targets())  # in a group nobody placed
    assert {i["id"] for i in screen.todos(layout, targets()).inputs} >= {"in_exit", "in_order"}
    layout["layouts"]["scoring"]["land"].append(
        {"ref": "g:sc_last", "x": 683, "y": 448, "w": 333, "h": 248}
    )
    assert "in_exit" in screen.used_inputs(layout, targets())  # placed on one device is enough
    assert {p["id"] for p in screen.partly_placed(layout)} == {
        "sc_last"
    }  # but it is not on all three
    layout = screen.link(line_screen(), targets())
    used = screen.used_inputs(layout, targets())
    assert {"in_stretches", "list1", "in_speedbump", "in_gap"} <= used


@pytest.mark.django_db
def test_a_stage_gets_its_own_copy_of_the_matching_template_or_an_empty_screen():
    stage = _run_stage()
    row = screen.for_stage(stage)
    assert row.template.name == "Rescue Line 2027" and row.template_hash == row.template.source_hash
    assert block(row.layout, "in_stretches.lop")["link"] == {
        "input": "in_stretches",
        "field": "lop",
    }
    assert screen.for_stage(stage) == row and RescueJudgeScreen.objects.count() == 1

    block(row.layout, "in_stretches.lop")["label"] = "Lack of progress (ours)"
    row.save()
    template = row.template
    template.layout = {
        **template.layout,
        "blocks": [
            {**b, "label": "Lack of progress (new)"} if b["id"] == "in_stretches.lop" else b
            for b in template.layout["blocks"]
        ],
    }
    template.source_hash = screen.layout_hash(template.layout)
    template.save()
    row.refresh_from_db()
    assert block(row.layout, "in_stretches.lop")["label"] == "Lack of progress (ours)"

    # a stage is offered its own element types, no other stage's
    second = _run_stage(tournament=stage.league.tournament, league=stage.league)
    mine = copies.rows(stage).get(document__id="speedbump")
    RescueElementType.objects.filter(pk=mine.pk).delete()
    assert "speedbump" not in screen.targets_for(stage).types
    assert "speedbump" in screen.targets_for(second).types

    # rules that match no template start empty (a Line stage: with its Stretches tile)
    rule_set = rule_set_for(second)
    rule_set.year = 2031
    rule_set.save()
    row = screen.for_stage(second)
    assert row.layout == screen.read(screen.empty(), league="line") and row.template is None

    # no rules, no screen
    third = _run_stage(league=stage.league)
    third.rescue_rules.delete()
    with pytest.raises(NoRuleSet):
        screen.for_stage(third)
    assert screen.todos_for(third) is None


@pytest.mark.django_db
def test_copying_a_tournament_copies_the_edited_screens_and_the_templates():
    source, target, other = TournamentFactory(), TournamentFactory(), TournamentFactory()
    league = _rescue_league(source, abbrev="RL")
    provision_rescue_league(league, "line")
    stage = league.stages.get(name="Main competition")
    row = screen.for_stage(stage)
    site = row.template  # a site library template: the copy keeps pointing at it
    mine = RescueJudgeScreenTemplate.objects.create(
        tournament=source,
        name="Our screen",
        league_type="line",
        year=2026,
        layout=site.layout,
        source_hash=site.source_hash,
    )
    row.template, row.template_hash = mine, mine.source_hash
    block(row.layout, "in_stretches.lop")["label"] = "Lack of progress (ours)"
    row.save()

    copy_setup(source, target)

    twin = target.leagues.get().stages.get(name="Main competition")
    copied = RescueJudgeScreen.objects.get(stage=twin)
    linked = block(copied.layout, "in_stretches.lop")
    assert linked["label"] == "Lack of progress (ours)"
    assert linked["link"] == {"input": "in_stretches", "field": "lop"}
    kept = block(RescueJudgeScreen.objects.get(stage=stage).layout, "in_stretches.lop")
    assert kept["label"] == "Lack of progress (ours)"
    copy = target.rescue_judge_screen_templates.get(name="Our screen")
    assert copy.pk != mine.pk and copy.layout == mine.layout and copy.league_type == "line"
    assert copied.template == copy
    assert not other.rescue_judge_screen_templates.exists()
    assert screen.templates_for(twin).filter(pk=copy.pk).exists()
    # the source's own are its own
    assert not screen.templates_for(stage).filter(pk=copy.pk).exists()
    assert screen.templates_for(stage).filter(pk__in=[mine.pk, site.pk]).count() == 2


# --- the clock's link to a Time input -----------------------------------------------------------


@pytest.fixture
def two_clocks():
    """A Line stage whose rules have a second Time input, ``time2``, limited to 120 s (the first,
    ``time1``, is 300 s)."""

    stage = _run_stage()
    rules = rule_set_for(stage)
    rules.definition["nodes"].append(
        {
            "id": "time2",
            "type": "time",
            "label": "Short time",
            "settings": {"limit": 120},
            "pos": {"x": 0, "y": 0},
        }
    )
    rules.save()
    run = RescueRunFactory(
        stage=stage, map=RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    )
    assert run.status == RescueRun.Status.PENDING
    return stage, run


def link_clock(stage, node):
    row = screen.for_stage(stage)
    row.layout = {**row.layout, "clock": {"link": {"input": node}}}
    row.save()


@pytest.mark.django_db
def test_the_clock_fills_the_linked_time_input_and_by_default_the_first_one_with_a_limit(
    two_clocks,
):

    stage, run = two_clocks
    assert bundle.build(stage)["limit"] == 480 and bundle.build(stage)["clock"] == {
        "input": "time1",
        "label": "Time",
    }
    link_clock(stage, "time2")
    built = bundle.build(stage, run)
    assert built["limit"] == 120 and built["clock"] == {"input": "time2", "label": "Short time"}
    assert built["screen"]["clock"] == {"link": {"input": "time2"}}
    assert time_limit(stage.pk) == 120
    set_no_show(run, save=False)
    assert run.time_seconds == 120  # the whole run time of the linked input

    # Start again from a template keeps the link while it names a Time input
    row = screen.for_stage(stage)
    screen.apply_template(row, row.template)
    assert row.layout["clock"] == {"link": {"input": "time2"}}
    row.layout["clock"] = {"link": {"input": "gone"}}
    screen.apply_template(row, row.template)
    assert "clock" not in row.layout


def test_the_clock_link_and_its_seconds_go_to_a_time_input_only():
    layout = line_screen()
    assert "clock" not in layout  # the bundled templates link no clock
    layout["clock"] = {"link": {"input": "in_exit"}}
    assert screen.read(layout)["clock"] == {"link": {"input": "in_exit"}}
    assert "clock" not in screen.link(layout, targets())  # a tick, not a Time input
    layout["clock"] = {"link": {"input": "time1"}}
    assert screen.link(layout, targets())["clock"] == {"link": {"input": "time1"}}
    layout["clock"] = {"link": None}
    assert "clock" not in screen.read(layout)
    for bad in ({"link": {"input": ""}}, {"link": {"control": "x"}}, {"other": 1}, []):
        with pytest.raises(screen.ScreenFormatError, match="clock"):
            screen.read({**layout, "clock": bad})

    graph = {"nodes": [{"id": t, "type": "time", "settings": {"limit": 300}} for t in ("t1", "t2")]}
    layout = {"inputs": {"t1": {"enter": "clock"}, "t2": {"enter": "clock"}}}
    assert build_values(layout, graph, None, {}, clock=90, clock_input="t2") == {"t2": 90}
    assert build_values(layout, graph, None, {}, clock=90) == {"t1": 90, "t2": 90}


def test_the_zone_stretch_ignores_the_route_crossing_the_entrance_tile_after_the_zone():
    doc = _map_with_two_checkpoints()  # its entrance is on tile 0,0,0
    doc["path"] = {**doc["path"], "evacuation_lop_index": 0}
    assert bundle.zone_round(doc, [("cp:1", ["0,0,0"]), ("last", ["0,0,0"])]) == "cp:1"
