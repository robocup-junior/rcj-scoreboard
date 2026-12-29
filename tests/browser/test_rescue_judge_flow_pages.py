"""The judge pages under a flow graph (judge screen v3): what a group is, which blocks a flow hides,
disables or switches, how the stretch moves, and that a reload brings the stretch back. The server's
real bundle is used; a test changes its flows on the way to the browser (the scoring page's HTML is
rewritten), so what is checked is the page's own code, taps, log and reload."""

import re

import pytest
from playwright.sync_api import expect

from rescue.models import RunPerson
from rescue.tests.factories import RescueRunFactory
from rescue.tests.judge_views_helpers import saved
from rescue.tests.maze_map_editor_helpers import maze_document
from tests.browser.judge_pages import (
    FRESH,
    add_act,
    block,
    maze_world,
    no_advance,
    open_page,
    score,
    settled,
    tile,
    with_flows,
)

pytestmark = pytest.mark.usefixtures("loop_screens")


def _a_block_a_flow_starts_hidden_appears_when_the_flow_shows_it(page, judged):
    def change(bundle):
        no_advance(bundle)
        block(bundle, "in_stretches.lop")["start_hidden"] = True
        add_act(bundle, "sc_stretch", "n3", do="show", tgt="b:in_stretches.lop")

    with_flows(page, change)
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    expect(page.get_by_text("Lack of progress")).to_have_count(0)
    page.get_by_role("button", name="No, not reached").click()
    expect(page.get_by_text("Lack of progress")).to_be_visible()
    expect(page.locator(".rj-tile-card .rj-stepper .rj-n").first).to_have_text("3")


def _review_lists_a_hidden_block_only_where_it_showed_or_was_entered(page, judged):
    def change(bundle):
        no_advance(bundle)
        block(bundle, "in_stretches.lop")["start_hidden"] = True
        add_act(bundle, "sc_stretch", "n3", do="show", tgt="b:in_stretches.lop")

    with_flows(page, change)
    judged.started(FRESH)
    open_page(page, judged, "review")
    expect(page.get_by_text("Checkpoint reached · stretch 1")).to_be_visible()
    expect(page.get_by_text("Lack of progress")).to_have_count(0)
    # entered while it showed, answer since changed: it still scores, so Review lists that stretch
    judged.started({**FRESH, "inputs": {"in_stretches": {"cp:1": {"lop": 2}}}})
    open_page(page, judged, "review")
    expect(page.get_by_text("Lack of progress · stretch")).to_have_count(1)


def _a_hidden_tile_block_does_not_come_back_as_the_rows_own_stepper(page, judged):
    with_flows(page, lambda b: b["screen"]["flows"]["sc_tile"].update(nodes=[], links=[]))
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    tile(page, "Blue tile").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("button", name=re.compile("^One more"))).to_have_count(0)


def _a_block_a_flow_disables_cannot_be_tapped(page, judged):
    def change(bundle):
        no_advance(bundle)
        add_act(bundle, "sc_stretch", "n3", do="disable", tgt="b:in_stretches.lop")

    with_flows(page, change)
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    stepper = page.locator(".rj-tile-card .rj-stepper").first
    expect(stepper.get_by_role("button", name="One more")).to_be_enabled()
    page.get_by_role("button", name="No, not reached").click()
    expect(stepper.get_by_role("button", name="One more")).to_be_disabled()
    expect(stepper.get_by_role("button", name="One less")).to_be_disabled()


def _yes_advances_the_stretch_tells_it_and_a_reload_keeps_it(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    expect(page.get_by_role("button", name=re.compile("Stretch 1.*current"))).to_be_visible()
    page.get_by_role("button", name="Yes, reached").first.click()
    expect(page.get_by_role("button", name=re.compile("Stretch 2.*current"))).to_be_visible()
    expect(page.locator(".rj-strip")).to_contain_text("Stretch 1 closed")
    settled(page)
    expect(page.locator(".rj-sync")).to_have_class(re.compile("ok"))

    page.reload()
    expect(page.get_by_role("button", name=re.compile("Stretch 2.*current"))).to_be_visible()
    expect(page.locator(".rj-strip")).to_have_count(0)  # the strip is for the moment only

    page.get_by_role(
        "button", name=re.compile("^Undo")
    ).click()  # the toolbar's Undo takes the Yes back
    expect(page.get_by_role("button", name=re.compile("Stretch 1.*current"))).to_be_visible()


def _a_switched_group_says_so_and_back_takes_it_away(page, judged):
    def change(bundle):
        no_advance(bundle)
        add_act(bundle, "sc_stretch", "n3", do="switch", tgt="g:sc_last", scope="run")

    with_flows(page, change)
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    expect(page.locator(".rj-switched")).to_have_count(0)
    page.get_by_role("button", name="No, not reached").click()
    banner = page.locator(".rj-switched")
    expect(banner).to_contain_text("Switched the run to Evacuation zone")
    banner.get_by_role("button", name=re.compile("^Back")).click()
    expect(banner).to_have_count(0)
    expect(page.get_by_role("button", name="Yes, reached")).to_be_visible()


def _a_group_the_map_switches_in_takes_the_stretch_tile_on_its_zone_stretch(page, judged):
    """As an organizer wires it in the Run flow: the Stretch group outside the zone, on a zone
    stretch a switch to the zone's group, which has no tile."""

    def change(bundle):
        bundle["map"]["rounds"][0]["zone"], bundle["map"]["rounds"][1]["zone"] = False, True
        for devices in bundle["screen"]["layouts"].values():
            for arr in devices.values():
                arr[:] = [t for t in arr if t["ref"] != "g:sc_last"]
        run = bundle["screen"]["flows"]["run"]
        run["nodes"] = [
            {"id": "z", "type": "src", "key": "m_zone", "x": 0, "y": 0},
            {"id": "no", "type": "cond", "val": "no", "x": 0, "y": 0},
            {"id": "yes", "type": "cond", "val": "yes", "x": 0, "y": 0},
            {"id": "show", "type": "act", "do": "show", "tgt": "g:sc_stretch", "x": 0, "y": 0},
            {"id": "sw", "type": "act", "do": "switch", "tgt": "g:sc_last", "x": 0, "y": 0},
        ]
        run["links"] = [
            {"from": a, "to": b}
            for a, b in [("z", "no"), ("z", "yes"), ("no", "show"), ("yes", "sw")]
        ]

    with_flows(page, change)
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    victims = page.get_by_text("Victims in the order rescued")
    expect(page.get_by_role("button", name="Yes, reached")).to_be_visible()
    expect(victims).to_have_count(0)
    page.get_by_role("button", name="Yes, reached").click()  # on to the zone's stretch
    expect(victims).to_be_visible()
    expect(page.locator(".rj-switched")).to_have_count(0)  # nothing to go back from

    open_page(page, judged, "review")
    expect(page.get_by_text("Checkpoint reached · stretch 1")).to_be_visible()
    expect(page.get_by_text("Checkpoint reached · stretch 2")).to_have_count(0)
    expect(victims).to_be_visible()


def _a_button_block_scores_nothing_and_sets_a_flow_off(page, judged):
    def change(bundle):
        bundle["screen"]["blocks"].append(
            {"id": "skip", "kind": "button", "label": "Skip the stretch"}
        )
        bundle["screen"]["groups"][0]["members"].append("skip")
        flow = bundle["screen"]["flows"]["sc_stretch"]
        flow["nodes"].append(
            {"id": "b1", "type": "src", "x": 0, "y": 0, "key": "answer", "block": "skip"}
        )
        flow["nodes"].append({"id": "b2", "type": "cond", "x": 0, "y": 0, "val": "yes"})
        flow["nodes"].append(
            {"id": "b3", "type": "act", "x": 0, "y": 0, "do": "advance", "tgt": None}
        )
        flow["links"] += [{"from": "b1", "to": "b2"}, {"from": "b2", "to": "b3"}]

    with_flows(page, change)
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    before = settled(page)
    skip = page.get_by_role("button", name="Skip the stretch")
    assert skip.evaluate("e => e.offsetHeight") >= 44
    skip.click()
    expect(page.get_by_role("button", name=re.compile("Stretch 2.*current"))).to_be_visible()
    expect(score(page)).to_have_text(before)


def _a_tile_can_be_switched_to_another_group_and_back(page, judged):
    def change(bundle):
        bundle["screen"]["blocks"].append(
            {"id": "swap", "kind": "button", "label": "Count it as a run tile"}
        )
        next(g for g in bundle["screen"]["groups"] if g["id"] == "sc_tile")["members"].append(
            "swap"
        )
        flow = bundle["screen"]["flows"]["sc_tile"]
        flow["nodes"] += [
            {"id": "s1", "type": "src", "x": 0, "y": 0, "key": "answer", "block": "swap"},
            {"id": "s2", "type": "cond", "x": 0, "y": 0, "val": "yes"},
            {
                "id": "s3",
                "type": "act",
                "x": 0,
                "y": 0,
                "do": "switch",
                "tgt": "g:sc_run",
                "scope": "tile",
            },
        ]
        flow["links"] += [{"from": "s1", "to": "s2"}, {"from": "s2", "to": "s3"}]

    with_flows(page, change)
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    blue = tile(page, "Blue tile")
    blue.click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("button", name="Count it as a run tile").click()
    banner = dialog.locator(".rj-switched")
    expect(banner).to_contain_text("Switched this tile to Run")
    expect(
        dialog.get_by_text("Exit bonus reached")
    ).to_be_visible()  # the Run group's blocks, on this tile
    banner.get_by_role("button", name=re.compile("^Back")).click()
    expect(dialog.locator(".rj-switched")).to_have_count(0)
    expect(dialog.get_by_text("Exit bonus reached")).to_have_count(0)


def _after_no_the_stretch_moves_on_and_asks_nothing_more(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    page.get_by_role("button", name="No, not reached").click()
    expect(page.locator(".rj-strip")).to_contain_text("Stretch 1 closed")
    expect(page.get_by_role("button", name=re.compile("Stretch 2.*current"))).to_be_visible()
    expect(page.get_by_text("What happened?")).to_have_count(0)  # No needs nothing more
    log = settled_log(page, judged)
    assert log["controls"]["reached"]["cp:1"] is False


def settled_log(page, judged):
    """The draft the server holds, once the page says it is saved."""
    expect(page.locator(".rj-sync")).to_have_class(re.compile("ok"))
    return saved(judged.refresh())


def _an_answer_corrected_in_review_does_not_move_the_stretch(page, judged):
    """Flows react on the Scoring page only: Review changes the answer and the score."""
    judged.started({**FRESH, "clock": {"seconds": 100}})
    open_page(page, judged, "review")
    page.get_by_role("button", name="Edit").first.click()
    page.get_by_role("button", name="No, not reached").first.click()
    log = settled_log(page, judged)
    assert log["controls"]["reached"]["cp:1"] is False
    edits = [
        x for e in log["events"] for x in (e.get("sets") or ([e["set"]] if "set" in e else []))
    ]
    assert edits  # the correction is logged
    assert all(x["path"][0] != "flow" for x in edits)


def _the_strip_shows_at_once_even_when_the_score_is_slow(page, judged):
    preview = re.compile(r".*/judge/preview/$")
    held = []
    page.route(
        preview, lambda route: held.append(route)
    )  # the server's number does not come until the routes continue
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    page.get_by_role("button", name="No, not reached").click()
    expect(page.locator(".rj-strip")).to_contain_text("Stretch 1 closed", timeout=1000)
    for route in held:  # let the held requests through, then the number arrives
        route.continue_()
    page.unroute(preview)
    settled(page)  # the held request is answered before the test ends


NO_ON_STRETCH_ONE = {
    **FRESH,
    "clock": {"seconds": 100},
    "inputs": {"in_stretches": {"cp:1": {"lop": 1}}},
    "controls": {"reached": {"cp:1": False}},
}


def _a_stretch_answered_no_shows_the_raised_number_on_review(page, judged):
    """The server scores at least 3 on a stretch answered No (the flow also closes it): Review says 3 and why."""
    judged.started(NO_ON_STRETCH_ONE)
    open_page(page, judged, "review")
    page.get_by_role("button", name="Edit").first.click()
    stepper = page.locator(
        ".rj-stepper", has=page.get_by_role("button", name="One more: Lack of progress")
    ).first
    expect(stepper.locator(".rj-n")).to_have_text("3")
    expect(
        page.get_by_text("At least 3 because the checkpoint was not reached").first
    ).to_be_visible()
    expect(page.get_by_text("Final: the checkpoint was reached")).to_have_count(0)


def _scoring_draws_a_closed_stretch_answered_no_as_review_does(page, judged):
    judged.started(NO_ON_STRETCH_ONE)
    open_page(page, judged, "scoring")
    drawn = page.evaluate(
        """() => {
          const bundle = JSON.parse(document.getElementById('judge-bundle').textContent);
          const holder = document.createElement('div');
          holder.style.width = '1280px';
          document.body.prepend(holder);
          const state = { start: { checks: {} }, controls: { reached: { 'cp:1': false } }, inputs: { in_stretches: { 'cp:1': { lop: 1 } } }, round: 'cp:1', ui: {} };
          const view = RCJJudge.Renderer.create(holder, { bundle, mode: 'judge', state });
          view.setPage('scoring');
          return [holder.querySelector('.rj-n').textContent, holder.textContent.includes('Final: the checkpoint was reached'), holder.textContent.includes('At least 3 because')];
        }"""
    )
    assert drawn == ["3", False, True]


def _a_closed_stretch_says_what_closed_it_when_no_rule_changes_its_number(page, judged):
    """Line Entry: No closes the stretch and raises nothing; the note must not say the checkpoint was reached."""

    def line_entry(bundle):
        flow = bundle["screen"]["flows"]["sc_stretch"]
        flow["nodes"] = [n for n in flow["nodes"] if n["id"] != "n5"]  # the raise to 3
        flow["links"] = [x for x in flow["links"] if x["to"] != "n5"]
        bundle["score_rules"] = []

    with_flows(page, line_entry)
    judged.started(NO_ON_STRETCH_ONE)
    open_page(page, judged, "scoring")
    drawn = page.evaluate(
        """() => {
          const bundle = JSON.parse(document.getElementById('judge-bundle').textContent);
          const holder = document.createElement('div');
          holder.style.width = '1280px';
          document.body.prepend(holder);
          const state = { start: { checks: {} }, controls: { reached: { 'cp:1': false } }, inputs: { in_stretches: { 'cp:1': { lop: 1 } } }, round: 'cp:1', ui: {} };
          const view = RCJJudge.Renderer.create(holder, { bundle, mode: 'judge', state });
          view.setPage('scoring');
          return [holder.textContent.includes('Stretch closed: the checkpoint was not reached'), holder.textContent.includes('Final: the checkpoint was reached')];
        }"""
    )
    assert drawn == [True, False]


def _a_blue_tile_has_one_visits_stepper_driven_by_the_tile_group(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    tile(page, "Blue tile").click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_text("Blue tile visits").first).to_be_visible()  # the tile group's block
    expect(dialog.get_by_role("button", name=re.compile("^One more"))).to_have_count(1)
    expect(dialog.get_by_text("Not linked")).to_have_count(0)
    dialog.get_by_role("button", name=re.compile("^One more")).click()
    dialog.get_by_role("button", name=re.compile("^One more")).click()
    expect(tile(page, "Blue tile")).to_contain_text("\u00d72")
    log = settled_log(page, judged)
    assert [v for rows in log["inputs"].values() for v in rows.values()] == [{"visits": 2}]
    page.keyboard.press("Escape")
    tile(page, "PHI victim").click()
    expect(page.get_by_role("dialog").get_by_text("Blue tile visits")).to_have_count(0)


def _a_tile_with_two_rows_of_the_input_keeps_a_stepper_for_the_row_the_block_does_not_edit(
    page, judged
):
    judged.map.definition = maze_document(
        size=(3, 1, 1), placed=[("blue", 1, 0, 0), ("blue", 1, 0, 0, "north")]
    )
    judged.map.save()
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    tile(page, "Blue tile").first.click()
    dialog = page.get_by_role("dialog")
    # the block edits one row; the other row keeps the list's own stepper
    expect(dialog.get_by_role("button", name=re.compile("^One more"))).to_have_count(2)


def reach_stretch_three(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    for n in (1, 2):
        page.get_by_role("button", name="Yes, reached").first.click()
        expect(
            page.get_by_role("button", name=re.compile(f"Stretch {n + 1}.*current"))
        ).to_be_visible()


def frame_boxes(page):
    return page.locator(".rj-frame-tile").evaluate_all(
        "els => els.map(e => e.getAttribute('style'))"
    )


def _a_stretch_number_shows_that_stretch_on_the_map_and_its_entries_can_be_changed(page, judged):
    reach_stretch_three(page, judged)
    settled(page)
    at_three = frame_boxes(page)
    stretch_one = page.get_by_role("button", name=re.compile("^Stretch 1"))

    stretch_one.click()
    expect(page.locator(".rj-gh").filter(has_text="Stretch 1 of 3")).to_be_visible()
    expect(page.get_by_role("button", name=re.compile("^Stretch 3.*current"))).to_have_attribute(
        "aria-current", "step"
    )
    assert (
        at_three and frame_boxes(page) and frame_boxes(page) != at_three
    )  # the map frames stretch 1's tiles

    # a stretch closed by Yes can be corrected here, without clearing its answer
    before = settled(page)
    page.locator(".rj-tile-card .rj-stepper").first.get_by_role("button", name="One more").click()
    expect(score(page)).not_to_have_text(before)
    expect(page.locator(".rj-sync")).to_have_class(re.compile("ok"))
    log = saved(judged.refresh())
    assert log["inputs"]["in_stretches"]["cp:1"]["lop"] == 1
    expect(score(page)).to_have_text(str(judged.post("preview", {"log": log}).json()["score"]))

    stretch_three = page.get_by_role("button", name=re.compile("^Stretch 3"))
    stretch_three.click()  # the run's own number shows its stretch again
    expect(page.locator(".rj-gh").filter(has_text="Stretch 3 of 3")).to_be_visible()
    assert frame_boxes(page) == at_three


def _correcting_another_stretch_fires_no_screen_event(page, judged):
    reach_stretch_three(page, judged)
    page.get_by_role("button", name=re.compile("^Stretch 1")).click()
    page.get_by_role("button", name="No, not reached").click()
    expect(page.get_by_text("At least 3 because the checkpoint was not reached")).to_be_visible()
    for name in ("Stretch 2, checkpoint reached", "Stretch 3.*current"):
        expect(page.get_by_role("button", name=re.compile(name))).to_be_visible()
    expect(
        page.get_by_role("button", name=re.compile("^Stretch 1, checkpoint not reached"))
    ).to_be_visible()
    expect(page.locator(".rj-gh").filter(has_text="Stretch 1 of 3")).to_be_visible()
    expect(page.locator(".rj-strip")).to_have_count(0)  # nothing advanced or closed

    page.get_by_role("button", name="Yes, reached").first.click()
    expect(page.get_by_text("At least 3 because the checkpoint was not reached")).to_have_count(0)
    expect(page.locator(".rj-tile-card .rj-stepper .rj-n").first).to_have_text("0")
    expect(page.get_by_role("button", name=re.compile("^Stretch 3.*current"))).to_be_visible()
    expect(page.locator(".rj-gh").filter(has_text="Stretch 1 of 3")).to_be_visible()
    expect(page.locator(".rj-strip")).to_have_count(0)


def _review_lists_a_tiles_answered_question_and_corrects_it(page, judged):
    def change(bundle):
        bundle["controls"]["touched"] = {"label": "Touched?", "per": "tile", "when": []}
        link = {"control": "touched"}
        bundle["screen"]["blocks"].append(
            {"id": "touched", "kind": "yesno", "label": "Touched?", "link": link}
        )
        # not a tile group's member: Review takes the question from the answer
        bundle["run"]["draft"]["controls"]["touched"] = {"0,0,0": True}

    with_flows(page, change)
    judged.started(FRESH)
    open_page(page, judged, "review")
    item = page.locator(".rj-item", has_text="Touched? · column 1, row 1")
    expect(item).to_contain_text("Yes")
    page.locator(".rj-grp", has_text="On the map").get_by_role("button", name="Edit").click()
    page.get_by_role("group", name="Touched?").get_by_role("button", name="No").click()
    expect(
        page.get_by_role("group", name="Touched?").get_by_role("button", name="No")
    ).to_have_attribute("aria-pressed", "true")


def _lack_of_progress_of_a_reached_stretch_is_corrected_in_review(page, judged):
    judged.started({**NO_ON_STRETCH_ONE, "controls": {"reached": {"cp:1": True}}})
    open_page(page, judged, "review")
    page.get_by_role("button", name="Edit").first.click()
    expect(page.get_by_role("button", name="One more: Lack of progress").first).to_be_enabled()


def _a_map_row_shows_the_scored_number_and_its_note_names_the_rule_that_fired(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    found = page.evaluate(
        """() => {
          const b = JSON.parse(document.getElementById('judge-bundle').textContent);
          const rule = (id, v) => ({ input: 'in_stretches', field: 'lop', scope: 'stretch', op: 'at_least', value: v,
            if: { is: { answer: id }, value: 'yes' } });
          b.controls.a = { label: 'A', per: 'round' };
          b.controls.z = { label: 'Z', per: 'round' };
          b.score_rules = [rule('a', 2), rule('z', 3)];
          const s = { controls: { a: { 'cp:1': true }, z: { 'cp:1': true } }, inputs: {}, clock: {} };
          const note = RCJJudge.Flow.scoreEffect(b, s, { link: { input: 'in_stretches', field: 'lop' } },
            { id: 'cp:1', input: 'in_stretches' });
          b.inputs.seen = { type: 'list', fields: { visits: { kind: 'count', side: 'judge', label: 'Visits' } } };
          b.score_rules = [{ input: 'seen', field: 'visits', scope: 'tile', op: 'set', value: 0,
            if: { is: { answer: 't' }, value: 'yes' } }];
          b.controls.t = { label: 'T', per: 'tile' };
          const row = { id: 'seen@0,0,0', input: 'seen', tile: '0,0,0' };
          b.map.rows = [row];
          const answered = { controls: { t: { '0,0,0': true } }, inputs: { seen: { [row.id]: { visits: 2 } } }, clock: {} };
          return [note.by, RCJJudge.Model.rowState(b, answered, row).values.visits];
        }"""
    )
    assert found == ["z", 0]


def stages(page, judged, *steps):
    """Runs each step on a run nobody has judged yet, with no rewritten bundle."""
    for i, step in enumerate(steps):
        if i:
            page.unroute_all(behavior="ignoreErrors")
            judged.run = RescueRunFactory(stage=judged.stage, map=judged.map, team=judged.team)
            RunPerson.objects.create(run=judged.run, user=judged.judge, role="rescue.judge")
        step(page, judged)


def test_a_flow_hides_shows_disables_and_switches_blocks_and_groups(page, judged):
    """One judged world, a new run for each way a flow changes what the judge sees."""
    stages(
        page,
        judged,
        _a_block_a_flow_starts_hidden_appears_when_the_flow_shows_it,
        _review_lists_a_hidden_block_only_where_it_showed_or_was_entered,
        _a_block_a_flow_disables_cannot_be_tapped,
        _a_switched_group_says_so_and_back_takes_it_away,
        _a_group_the_map_switches_in_takes_the_stretch_tile_on_its_zone_stretch,
        _a_button_block_scores_nothing_and_sets_a_flow_off,
    )


def test_the_stretch_moves_on_its_answer_and_another_stretch_can_be_corrected(page, judged):
    """One judged world, a new run for each way the stretch moves."""
    stages(
        page,
        judged,
        _yes_advances_the_stretch_tells_it_and_a_reload_keeps_it,
        _after_no_the_stretch_moves_on_and_asks_nothing_more,
        _an_answer_corrected_in_review_does_not_move_the_stretch,
        _the_strip_shows_at_once_even_when_the_score_is_slow,
        _a_stretch_number_shows_that_stretch_on_the_map_and_its_entries_can_be_changed,
        _correcting_another_stretch_fires_no_screen_event,
    )


def test_a_closed_stretch_and_review_show_what_scored(page, judged):
    """One judged world, a new run for each thing Scoring and Review draw."""
    stages(
        page,
        judged,
        _a_stretch_answered_no_shows_the_raised_number_on_review,
        _scoring_draws_a_closed_stretch_answered_no_as_review_does,
        _a_closed_stretch_says_what_closed_it_when_no_rule_changes_its_number,
        _lack_of_progress_of_a_reached_stretch_is_corrected_in_review,
        _review_lists_a_tiles_answered_question_and_corrects_it,
        _a_map_row_shows_the_scored_number_and_its_note_names_the_rule_that_fired,
    )


def test_a_maze_tile_shows_the_blocks_its_group_flow_gives_it(page, judged):
    """One Maze run world, a new run for each tile rule."""
    maze_world(judged)
    stages(
        page,
        judged,
        _a_hidden_tile_block_does_not_come_back_as_the_rows_own_stepper,
        _a_tile_can_be_switched_to_another_group_and_back,
        _a_blue_tile_has_one_visits_stepper_driven_by_the_tile_group,
        _a_tile_with_two_rows_of_the_input_keeps_a_stepper_for_the_row_the_block_does_not_edit,  # redraws the map
    )
