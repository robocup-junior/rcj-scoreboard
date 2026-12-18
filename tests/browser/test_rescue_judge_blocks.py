"""The judge screen designer's Blocks and Conditions tabs (JavaScript): making, renaming and grouping
blocks, and the Conditions graph over the rules of a Yes/No question. What Save writes and refuses is
tested beside the views (rescue/tests/test_judge_designer.py)."""

import pytest
from django.conf import settings
from django.test import Client
from playwright.sync_api import expect

from core.models import TournamentMembership
from rescue.tests.factories import RescueMapFactory
from rescue.tests.rules_helpers import stage_url
from rescue.tests.views_helpers import _map_with_two_checkpoints, _member, _run_stage

LOP = "Lack of progress · Stretches between checkpoints"


@pytest.fixture
def designer(db, context, live_server, page):
    stage = _run_stage()
    RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    client = Client()
    client.force_login(_member(stage.league.tournament, TournamentMembership.Role.HOST))
    cookie = client.cookies[settings.SESSION_COOKIE_NAME].value
    context.add_cookies(
        [{"name": settings.SESSION_COOKIE_NAME, "value": cookie, "url": live_server.url}]
    )
    page.goto(stage_url("rescue:stage_judge_screen", stage))
    expect(page.locator("#jd-tab-blocks")).to_be_visible()
    return page


def api(page, expression):
    return page.evaluate(f"() => {{ const a = window.RCJDesigner.App.api; return {expression}; }}")


def blocks_tab(page):
    page.locator("#jd-tab-blocks").click()
    return page.locator("#jd-panel-blocks")


def conditions_tab(page):
    page.locator("#jd-tab-conditions").click()
    return page.locator("#jd-panel-conditions")


def add_block(panel, label, kind, link):
    panel.locator(".bk-main").get_by_role("button", name="+ New block").click()
    inspector = panel.locator(".bk-insp")
    inspector.get_by_label("Kind").select_option(kind)
    inspector.get_by_label("Label", exact=True).fill(label)
    inspector.get_by_label("Linked to").select_option(label=link)
    inspector.get_by_role("button", name="Add block").click()
    return inspector


def test_a_new_block_is_linked_marked_as_added_here_and_renamed(designer):
    page = designer
    panel = blocks_tab(page)
    inspector = add_block(panel, "Robot touched the wall", "counter", LOP)

    row = panel.locator("tr", has_text="Robot touched the wall")
    expect(row).to_contain_text("Added in this stage")
    expect(row).to_contain_text(LOP)
    assert api(page, "a.doc().blocks.at(-1).link") == {"input": "in_stretches", "field": "lop"}
    assert api(page, "a.doc().blocks.at(-1).origin") == "stage"

    inspector.get_by_label("Label", exact=True).fill("Robot touched a wall")
    expect(panel.locator("tr", has_text="Robot touched a wall")).to_have_count(1)
    expect(page.locator("#jd-save")).to_be_enabled()
    page.locator("#jd-undo").click()
    page.locator("#jd-undo").click()  # the rename, then the new block
    expect(panel.locator("tr", has_text="Robot touched")).to_have_count(0)


def test_a_group_takes_blocks_and_deleting_it_leaves_them_unplaced_in_a_valid_arrangement(designer):
    page = designer
    panel = blocks_tab(page)
    add_block(panel, "Gate open", "checkbox", "Not linked")
    panel.locator(".bk-main").get_by_role("button", name="+ New group").click()
    inspector = panel.locator(".bk-insp")
    inspector.get_by_label("Label", exact=True).fill("Gate")
    inspector.get_by_label("Gate open").check()
    inspector.get_by_role("button", name="Add group").click()
    expect(panel.locator('tr[data-sel^="grp:"]', has_text="Gate")).to_have_count(1)
    assert api(page, "a.doc().groups.at(-1).members.length") == 1

    # a placed group goes with its tile; its members stay as blocks, placed nowhere
    evacuation = api(page, "a.doc().groups.find(g => g.label === 'Evacuation zone').id")
    panel.locator('tr[data-sel^="grp:"]', has_text="Evacuation zone").get_by_role("button").click()
    inspector.get_by_role("button", name="Delete group").click()
    assert api(page, "a.doc().groups.map(g => g.label)") == ["Stretch", "Gate"]
    assert api(page, "a.doc().blocks.some(b => b.label === 'Exit bonus reached')")
    assert not api(
        page,
        f"Object.values(a.doc().layouts).some(p => Object.values(p).some(arr => arr.some(t => t.ref === 'g:{evacuation}')))",
    )


def test_a_block_joining_a_placed_group_leaves_its_own_tile_and_the_group_tile_stays_valid(
    designer,
):
    """Runs the operation on a copy of the draft: placing a block by hand takes a long drag."""
    result = designer.evaluate(
        """() => {
        const D = window.RCJDesigner, S = D.App.state(), info = S.data.bundle.tiles;
        const doc = JSON.parse(JSON.stringify(S.doc)), g = doc.groups.find(x => x.repeat === 'stretch');
        doc.blocks.push({id: 'extra', kind: 'counter', label: 'Extra', enter: 'stepper', link: null, origin: 'stage'});
        const arr = doc.layouts.scoring.land, lim = D.Layouts.limits(doc, info, 'b:extra');
        arr.push(Object.assign({ref: 'b:extra'}, D.Layouts.spot(arr, lim, info.grid.rows.land)));
        const ctx = {api: {newId: p => p + '1'}, doc, controls: {}, data: S.data};
        D.BlockOps.addMember(ctx, g, 'extra');
        const tile = arr.find(t => t.ref === 'g:' + g.id), want = D.Layouts.limits(doc, info, 'g:' + g.id);
        return {own: arr.some(t => t.ref === 'b:extra'), h: tile && tile.h, min: want.min[1],
                overlaps: arr.some((t, i) => arr.slice(i + 1).some(o => D.Layouts.overlap(t, o)))};
      }"""
    )
    assert result["own"] is False
    assert result["h"] is None or result["h"] >= result["min"]
    assert result["overlaps"] is False


def seeded_nodes(panel):
    return panel.locator(".rg-node")


def test_the_graph_draws_the_seeded_rules_and_a_number_edited_there_changes_the_controls(designer):
    page = designer
    panel = conditions_tab(page)
    expect(seeded_nodes(panel).filter(has_text="Checkpoint reached")).to_have_count(1)
    expect(seeded_nodes(panel).filter(has_text="is No")).to_have_count(1)
    action = seeded_nodes(panel).filter(has_text="Raise Lack of progress to at least 3")
    expect(action).to_have_count(1)
    assert api(page, "a.controls().reached.rules.find(r => !r.is).n") == "3"

    action.locator(".rg-node-head").click()
    panel.get_by_label("Number N").fill("4")
    expect(seeded_nodes(panel).filter(has_text="to at least 4")).to_have_count(1)
    assert api(page, "a.controls().reached.rules.find(r => !r.is).n") == "4"
    expect(page.locator("#jd-save")).to_be_enabled()


def test_a_chain_is_written_to_the_controls_only_once_it_is_complete(designer):
    page = designer
    panel = conditions_tab(page)
    before = api(page, "a.controls().reached.rules.length")
    panel.get_by_role("button", name="+ Block answer").click()
    panel.get_by_role("button", name="+ is Yes").click()
    panel.get_by_role("button", name="+ Raise to at least N").click()

    expect(panel.get_by_text("is not complete")).to_be_visible()
    assert api(page, "a.controls().reached.rules.length") == before
    expect(page.locator("#jd-save")).to_be_disabled()

    panel.get_by_role("button", name="+ Target").click()
    panel.get_by_label("Changes", exact=True).select_option(
        label="Lack of progress · of this stretch"
    )
    expect(panel.get_by_text("Every condition is complete.")).to_be_visible()
    assert api(page, "a.controls().reached.rules.length") == before + 1
    expect(page.locator("#jd-save")).to_be_enabled()


@pytest.mark.parametrize(
    ("saved", "advice"),
    [
        (True, "Add a new question in a group repeated per stretch"),
        (False, "Put its block in a group"),
    ],
)
def test_the_hint_for_a_per_run_question_asked_to_change_a_stretch_field_matches_what_save_does(
    designer, saved, advice
):
    """A saved question keeps its `per` (designer_save), so moving its block does not help; a new one follows its block."""
    page = designer
    api(
        page,
        f"""a.commit("per run", () => {{
            a.controls().reached.per = "run";
            if ({str(saved).lower()}) a.data().bundle.controls.reached.per = "run";
            else delete a.data().bundle.controls.reached;
        }})""",
    )
    panel = conditions_tab(page)
    expect(panel.get_by_text("is not complete")).to_contain_text("once per run")
    expect(panel.get_by_text("is not complete")).to_contain_text(advice)
    expect(panel.get_by_text("is not complete")).to_contain_text(
        "is saved as" if saved else "is asked"
    )


@pytest.mark.console_errors_ok(
    "the test plants a rule on a derived input; the preview refuses it with a 400"
)
def test_a_rule_the_graph_cannot_draw_is_kept_as_saved_when_another_chain_of_its_question_is_edited(
    designer,
):
    page = designer
    api(
        page,
        """a.commit("derived", () => a.controls().reached.rules.push(
            {id: "u1", is: true, op: "add", input: "derived_count", field: null, n: "2"}))""",
    )
    panel = conditions_tab(page)
    expect(seeded_nodes(panel).filter(has_text="derived_count")).to_have_count(0)
    expect(seeded_nodes(panel).filter(has_text="Kept as saved")).to_have_count(1)

    seeded_nodes(panel).filter(has_text="Raise Lack of progress").locator(".rg-node-head").click()
    panel.get_by_label("Number N").fill("4")
    assert api(page, "a.controls().reached.rules.find(r => r.op === 'at_least').n") == "4"
    assert api(page, "a.controls().reached.rules.filter(r => r.id === 'u1').length") == 1

    seeded_nodes(panel).filter(has_text="Checkpoint reached").locator(".rg-node-head").click()
    expect(
        panel.get_by_text("Kept as saved: When the answer is Yes: Add 2 to derived_count")
    ).to_be_visible()
