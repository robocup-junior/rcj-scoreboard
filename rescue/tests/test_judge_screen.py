"""The judge screen: its format, linking by id, the To dos, a stage's own copy of a library template."""

import copy
import json

import pytest

from rescue.judge import screen
from rescue.judge.models import RescueJudgeScreen, RescueJudgeScreenTemplate
from rescue.rules import library
from rescue.rules.layout.starter import starter
from rescue.rules.service import NoRuleSet, rule_set_for
from rescue.tests.views_helpers import _run_stage

RULES = {
    e["name"]: e["definition"]
    for e in json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
}
LINE = RULES["Rescue Line 2026"]
TEMPLATES = {
    e["name"]: e["layout"]
    for e in json.loads(library.BUNDLED_TEMPLATES.read_text(encoding="utf-8"))["templates"]
}
TYPES = {i: {"id": i, "link": {"input": f"in_{i}"}} for i in ("speedbump", "ramp", "obstacle")}


def targets(graph=LINE, types=TYPES):
    return screen.Targets.of(graph, starter(graph), types)


def line_screen():
    return screen.read(TEMPLATES["Rescue Line 2026"])


def test_a_screen_reads_back_unchanged_and_a_higher_version_or_a_stray_section_is_refused():
    layout = line_screen()
    assert screen.read(json.loads(json.dumps(layout))) == layout
    with pytest.raises(screen.ScreenFormatError, match="version 2"):
        screen.read({**layout, "version": 2})
    stray = copy.deepcopy(layout)
    stray["elements"][0]["section"] = "nowhere"
    with pytest.raises(screen.ScreenFormatError, match="section that does not exist"):
        screen.read(stray)


def test_a_template_copied_into_a_stage_links_by_id_and_leaves_the_rest_not_linked():
    layout = line_screen()
    assert all(e["link"] is None for e in layout["elements"])  # a template links nothing
    linked = screen.link(layout, targets())
    links = {e["id"]: e["link"] for e in linked["elements"]}
    assert links["in_stretches.lop"] == {"input": "in_stretches", "field": "lop"}
    assert links["in_exit"] == {"input": "in_exit"}
    assert links["in_order"] == {"input": "in_order"}
    assert links["reached"] == {"control": "reached"}  # the starter's control of the rules
    chips = {c["id"]: c["link"] for c in linked["chips"]}
    assert chips["in_gap"] == {"input": "in_gap"}  # from the tile graphics: an input, no type
    assert chips["ramp"] == {"element_type": "ramp"}
    assert chips["seesaw"] is None  # the stage has no such element type


def test_a_link_to_something_the_rules_no_longer_have_is_dropped_and_a_wrong_kind_is_refused():
    layout = line_screen()
    elements = {e["id"]: e for e in layout["elements"]}
    elements["in_exit"]["link"] = {"input": "gone"}
    elements["in_stretches.lop"]["link"] = {"input": "in_exit"}  # a tick under a counter
    elements["in_order"]["id"] = "mine"
    elements["in_order"]["link"] = {"input": "in_order"}  # linked by hand under another id: kept
    linked = {e["id"]: e["link"] for e in screen.link(layout, targets())["elements"]}
    assert linked["in_exit"] == {"input": "in_exit"}  # dropped, then matched by its id again
    assert linked["in_stretches.lop"] == {"input": "in_stretches", "field": "lop"}
    assert linked["mine"] == {"input": "in_order"}


def test_the_to_dos_name_inputs_on_no_page_and_elements_and_chips_not_linked():
    layout = screen.link(line_screen(), targets())
    found = screen.todos(layout, targets())
    assert [i["id"] for i in found.inputs] == ["in_seesaw"]  # no element type, no chip: on no page
    assert [c["id"] for c in found.chips] == ["seesaw"]
    assert found.elements == []
    assert found.sentence() == "1 input not used, 1 map chip not linked"

    unlinked = {
        "id": "silver",
        "page": "scoring",
        "section": "sc_last",
        "kind": "checkbox",
        "label": "Silver strip crossed",
        "enter": "checkbox",
        "link": None,
    }
    text = {**unlinked, "id": "hint", "kind": "text", "enter": "text", "label": "Say hello."}
    layout["elements"] += [unlinked, text]
    found = screen.todos(layout, targets())
    assert [e["id"] for e in found.elements] == ["silver"]  # instruction text never needs a link


def test_a_round_field_is_every_round_lists_and_a_map_chip_covers_the_input_its_type_feeds():
    layout = screen.link(line_screen(), targets())
    used = screen.used_inputs(layout, targets())
    assert {"in_stretches", "list1", "in_speedbump", "in_gap"} <= used


@pytest.mark.django_db
def test_a_stage_gets_its_own_copy_of_the_matching_template_and_keeps_it_when_the_template_changes():
    stage = _run_stage()
    row = screen.for_stage(stage)
    assert row.template.name == "Rescue Line 2026" and row.template_hash == row.template.source_hash
    assert row.layout["elements"][0]["link"] == {"input": "in_stretches", "field": "lop"}
    assert screen.for_stage(stage) == row and RescueJudgeScreen.objects.count() == 1

    row.layout["elements"][0]["label"] = "Lack of progress (ours)"
    row.save()
    template = row.template
    template.layout = {**template.layout, "chips": []}
    template.source_hash = screen.layout_hash(template.layout)
    template.save()
    row.refresh_from_db()
    assert row.layout["elements"][0]["label"] == "Lack of progress (ours)"
    assert screen.update_available(row)
    screen.apply_template(row, template)
    assert row.layout["elements"][0]["label"] == "Lack of progress"
    assert not screen.update_available(row)


@pytest.mark.django_db
def test_a_stage_whose_rule_set_matches_no_template_starts_empty():
    stage = _run_stage()
    rule_set = rule_set_for(stage)
    rule_set.year = 2031
    rule_set.save()
    row = screen.for_stage(stage)
    assert row.layout == screen.empty() and row.template is None


@pytest.mark.django_db
def test_loading_the_bundled_templates_twice_changes_nothing_and_never_touches_an_admins_row():
    assert library.load_bundled_templates() == len(TEMPLATES)
    assert library.load_bundled_templates() == 0
    mine = RescueJudgeScreenTemplate.objects.create(
        name="Our own", league_type="line", year=2026, layout=screen.empty()
    )
    assert library.load_bundled_templates() == 0
    mine.refresh_from_db()
    assert mine.layout == screen.empty()
    edited = RescueJudgeScreenTemplate.objects.get(name="Rescue Maze 2026")
    edited.notes = "changed"
    edited.save()
    assert library.load_bundled_templates() == 1  # a bundled row is the file's again


@pytest.mark.django_db
def test_a_stage_without_rules_has_no_screen():
    stage = _run_stage()
    stage.rescue_rules.delete()
    with pytest.raises(NoRuleSet):
        screen.for_stage(stage)
    assert screen.todos_for(stage) is None


@pytest.mark.django_db
def test_a_stage_is_offered_its_own_element_types_and_no_other_stages():
    from rescue.elements import copies
    from rescue.models import RescueElementType

    first = _run_stage()
    second = _run_stage(tournament=first.league.tournament, league=first.league)
    mine = copies.rows(first).get(document__id="speedbump")
    RescueElementType.objects.filter(pk=mine.pk).delete()
    assert "speedbump" not in screen.targets_for(first).types
    assert "speedbump" in screen.targets_for(second).types
    row = screen.for_stage(first)
    assert all(e["link"] != {"element_type": "speedbump"} for e in row.layout["chips"])


@pytest.mark.django_db
def test_copying_a_tournament_gives_the_twin_stage_the_edited_screen_linked_to_its_own_rules():
    from core.setup.copy_tournament import copy_setup
    from core.tests.factories import TournamentFactory
    from rescue.tests.views_helpers import _rescue_league

    source, target = TournamentFactory(), TournamentFactory()
    league = _rescue_league(source, abbrev="RL")
    from rescue.league_provisioning import provision_rescue_league

    provision_rescue_league(league, "line")
    stage = league.stages.get(name="Main competition")
    row = screen.for_stage(stage)
    row.layout["elements"][0]["label"] = "Lack of progress (ours)"
    row.save()
    copy_setup(source, target)
    twin = target.leagues.get().stages.get(name="Main competition")
    mine = RescueJudgeScreen.objects.get(stage=twin)
    assert mine.layout["elements"][0]["label"] == "Lack of progress (ours)"
    assert mine.layout["elements"][0]["link"] == {"input": "in_stretches", "field": "lop"}
    assert RescueJudgeScreen.objects.get(stage=stage).layout["elements"][0]["label"] == (
        "Lack of progress (ours)"
    )
