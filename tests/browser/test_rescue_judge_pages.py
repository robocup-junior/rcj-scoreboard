"""The judge pages' JavaScript: taps on the map, the server's number, what a reload keeps, a blocked
start check, and the layout on a tablet and a phone. What the server does with a log is tested
beside the views (rescue/tests/test_judge_views.py); nothing here checks a score by itself."""

import json
import re
from itertools import pairwise

import pytest
from django.conf import settings
from django.test import Client
from playwright.sync_api import expect

from rescue.maps import format as map_format
from rescue.models import RescueRun
from rescue.rules.service import time_limit
from rescue.run_writes import status_change
from rescue.tests.judge_views_helpers import LOG, png_url, saved
from rescue.tests.line_map_helpers import line_doc
from rescue.tests.rules_helpers import stage_url
from tests.browser.judge_pages import (
    FRESH,
    laid_out,
    maze_world,
    no_advance,
    open_page,
    score,
    settled,
    tile,
    with_flows,
)

pytestmark = pytest.mark.usefixtures("loop_screens")


def dead_end_map(world):
    """The route runs out to a dead end and back: the speed bump is passed in two directions."""
    world.map.definition = {
        **line_doc(["h* h h dead_w"], {(1, 0): {"speedbump": 1}}),
        "name": "Dead end",
        "finished": True,
    }
    world.map.save()


def straight_map(world):
    """The route runs straight over a speed bump: one tile, one direction, one tick."""
    world.map.definition = {
        **line_doc(["h* h h h"], {(1, 0): {"speedbump": 1}}),
        "name": "Straight",
        "finished": True,
    }
    world.map.save()


#: What a map's <svg> (the editor's or the judge's) draws, and where.
DRAWN = """(root) => {
  const all = (sel, of) => [...document.querySelectorAll(`${root} ${sel}`)].map(of).sort();
  return { ground: all(".med-layer-base path", (e) => e.getAttribute("d")),
    tiles: all(".med-tile", (e) => e.getAttribute("transform")),
    walls: all(".med-wall", (e) => `${e.dataset.x},${e.dataset.y},${e.dataset.side}`),
    elements: all(".med-el", (e) => `${e.dataset.id} ${e.getAttribute("transform")}`),
    routeNumbers: all(".med-badge", (e) => `${e.textContent} ${e.getAttribute("transform")}`),
    border: document.querySelectorAll(`${root} .med-border`).length };
}"""


def test_the_judge_map_is_the_editors_with_no_removed_tile_and_no_line_at_a_line_fields_end(
    page, judged, context, live_server
):
    doc = line_doc(["h* h h h", ". . . ."], {(1, 0): {"speedbump": 1}}, walls=[(0, 1, "north")])
    judged.map.definition = map_format.read(
        {**doc, "holes": [[2, 1], [3, 1]], "name": "Cut", "finished": True}
    )
    judged.map.save()
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    judge = page.evaluate(DRAWN, "#judge-app svg.rj-img")
    assert judge["ground"][0].count("M") == 6  # eight cells, two of them removed
    assert judge["border"] == 0 and len(judge["tiles"]) == 4 == len(judge["routeNumbers"])
    button = tile(page, "Speed bump").bounding_box()
    under = page.locator('#judge-app .med-tile[data-x="1"][data-y="0"]').bounding_box()
    for at, size in (("x", "width"), ("y", "height")):
        assert abs((button[at] + button[size] / 2) - (under[at] + under[size] / 2)) < 2

    host = Client()
    host.force_login(judged.host)
    cookie = host.cookies[settings.SESSION_COOKIE_NAME].value
    context.add_cookies(
        [{"name": settings.SESSION_COOKIE_NAME, "value": cookie, "url": live_server.url}]
    )
    page.goto(
        live_server.url + stage_url("rescue:stage_map_editor", judged.stage, map_pk=judged.map.pk)
    )
    expect(page.locator(".med-svg .med-tile").first).to_be_attached()
    editor = page.evaluate(DRAWN, ".med-svg")
    assert editor.pop("border") == 1  # the editor outlines the field; a Line judge map does not
    judge.pop("border")
    assert judge == editor


def test_review_and_the_captains_step_show_the_scored_map_read_only(page, judged):
    straight_map(judged)
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    page.get_by_role("button", name="Start clock").click()
    page.get_by_role("dialog").get_by_role("button", name="Start clock").click()
    tile(page, "Speed bump").click()
    page.get_by_role("button", name="End of run").click()
    page.get_by_role("dialog").get_by_role("button", name="End of run").click()
    for _ in range(40):  # the draft goes out about a second after the tap
        if saved(judged.refresh()).get("clock", {}).get("seconds") is not None:
            break
        page.wait_for_timeout(250)
    signed = judged.post("sign", {"role": "judge", "name": "Jo Judge", "image": png_url()})
    assert signed.status_code == 200, signed.json()
    open_page(page, judged, "review")
    scored = page.locator(".rj-t-rv_map .rj-maptile")
    expect(scored).to_have_count(1)
    expect(scored).to_be_disabled()
    expect(scored).to_have_attribute("aria-pressed", "true")
    expect(scored.locator(".rj-box")).to_have_text("✓")
    expect(page.locator(".rj-t-rv_map .rj-frame-tile")).to_have_count(0)

    page.get_by_role("button", name=re.compile("Hand the tablet to the captain")).click()
    on_step = page.get_by_role("dialog").locator(".rj-maptile")
    expect(on_step).to_be_disabled()
    expect(on_step).to_have_attribute("aria-pressed", "true")


def test_a_tile_with_one_yes_no_row_is_scored_by_a_tap_and_taken_back_by_another(page, judged):
    straight_map(judged)
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    name = "Speed bump"
    first = tile(page, name)
    expect(first).to_have_attribute("aria-pressed", "false")

    first.click()
    expect(first).to_have_attribute("aria-pressed", "true")
    expect(first.locator(".rj-box")).to_have_text("✓")
    expect(page.get_by_role("dialog")).to_have_count(0)  # nothing to choose: no list
    expect(page.get_by_role("button", name=re.compile(f"Undo: {name}"))).to_be_visible()
    settled(page)
    page.reload()
    expect(tile(page, name)).to_have_attribute("aria-pressed", "true")

    tile(page, name).click()
    expect(tile(page, name)).to_have_attribute("aria-pressed", "false")


def test_redo_puts_back_what_undo_took_and_a_new_tap_ends_it(page, judged):
    straight_map(judged)
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    name = "Speed bump"
    redo = page.locator('[data-a="redo"]')
    expect(redo).to_be_disabled()
    tile(page, name).click()
    page.get_by_role("button", name=re.compile(f"Undo: {name}")).click()
    expect(tile(page, name)).to_have_attribute("aria-pressed", "false")
    expect(redo).to_have_attribute("title", re.compile(f"^Redo: {name}"))
    expect(redo).to_have_attribute("aria-label", re.compile(f"^Redo: {name}"))

    redo.click()
    expect(tile(page, name)).to_have_attribute("aria-pressed", "true")
    expect(redo).to_be_disabled()
    settled(page)
    page.reload()  # the redo stack is not kept: the redone tap is, as a new event
    expect(tile(page, name)).to_have_attribute("aria-pressed", "true")

    page.get_by_role("button", name=re.compile(f"Undo: {name}")).click()
    expect(redo).to_be_enabled()
    page.get_by_role("button", name="One more: Lack of progress").click()  # a new edit
    expect(redo).to_be_disabled()


def test_a_tile_passed_in_two_directions_opens_a_list_and_a_tap_ticks_one_row_only(page, judged):
    dead_end_map(judged)
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    bump = tile(page, "Speed bump")
    expect(bump).to_contain_text("0/2")  # out to the dead end and back: one tick per direction

    bump.click()
    rows = page.get_by_role("dialog").locator(".rj-toggle")
    expect(rows).to_have_count(2)
    expect(bump).to_have_attribute("aria-expanded", "true")
    rows.nth(0).click()
    expect(rows.nth(0)).to_have_attribute("aria-pressed", "true")
    expect(rows.nth(1)).to_have_attribute("aria-pressed", "false")
    expect(bump).to_contain_text("1/2")
    expect(page.get_by_role("button", name=re.compile("Undo: Speed bump"))).to_be_visible()

    page.keyboard.press("Escape")  # closes the list and gives the tile the focus back
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(bump).to_be_focused()
    settled(page)
    page.reload()
    expect(tile(page, "Speed bump")).to_contain_text("1/2")


def test_a_lone_blue_tile_and_a_lone_victim_open_their_entry_and_are_not_ticked_by_the_tap(
    page, judged
):
    maze_world(judged)
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    # the outer wall of a Maze map is drawn
    expect(page.locator("#judge-app svg.rj-img .med-border")).to_have_count(1)
    blue = tile(page, "Blue tile")
    blue.click()
    expect(blue.locator(".rj-box")).to_have_count(0)  # counts are entered, not ticked
    visits = page.get_by_role("dialog").get_by_role("button", name=re.compile("^One more"))
    visits.click()
    expect(blue).to_contain_text("\u00d71")

    victim = tile(page, "PHI victim")
    victim.click()
    entry = page.get_by_role("dialog")
    expect(entry).to_be_visible()
    expect(entry.get_by_role("button", name=re.compile("scored"))).to_have_attribute(
        "aria-pressed", "false"
    )
    expect(victim).to_contain_text("0/1")  # opening the entry scores nothing


def test_a_type_named_with_markup_is_drawn_as_text_on_the_map_and_runs_nothing(page, judged):
    """An element type's name is free text that every judge's tablet draws as a tile label and a button."""
    maze_world(judged)
    name = '<img src=x onerror="window.__xss=1">'

    def rename(bundle):
        for row in bundle["map"]["rows"]:
            if row["type"] == "phi":
                row["name"] = name

    with_flows(page, rename)
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    victim = tile(page, "<img")
    expect(victim).to_have_count(1)
    victim.click()
    expect(page.get_by_role("dialog")).to_contain_text(name)
    assert page.locator("img[src='x']").count() == 0
    assert page.evaluate("window.__xss") is None


def staff_reset(judged):
    run = judged.refresh()
    status_change(run, RescueRun.Status.PENDING)


def test_the_tablets_copy_does_not_come_back_when_staff_reset_the_run(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    page.get_by_role("button", name="Yes, reached").first.click()
    sync = page.locator(".rj-sync")
    expect(sync).to_have_class(
        re.compile("ok")
    )  # the server has it: only the tablet's copy is left
    # someone else finished the run and staff reset it to Not started: the server's draft is empty
    staff_reset(judged)

    open_page(page, judged, "start")  # the tablet's copy has the checks done; the server's is empty
    expect(page.get_by_role("button", name="Confirm all")).to_be_visible()
    expect(page.get_by_role("button", name=re.compile("start scoring"))).to_be_disabled()


@pytest.mark.console_errors_ok("the refused save is a 409 or 401 in the console")
@pytest.mark.parametrize(
    ("status", "body", "kept"),
    [
        (409, '{"error": "captain_signed", "message": "The captain has signed."}', False),
        (409, '{"error": "moved", "message": "Another tablet wrote. Reload."}', False),
        (401, '{"error": "Sign in first."}', True),
    ],
    ids=["captain signed", "another tablet wrote", "signed out"],
)
def test_a_refused_save_offers_a_reload_and_only_a_final_one_drops_the_tablets_copy(
    page, judged, status, body, kept
):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    page.route(
        "**/judge/draft/",
        lambda route: route.fulfill(status=status, content_type="application/json", body=body),
    )
    page.get_by_role("button", name="Yes, reached").first.click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("Reload" if not kept else "Sign in again")
    expect(page.locator(".rj-sync")).not_to_contain_text("Saved")
    page.unroute("**/judge/draft/")
    dialog.get_by_role("button", name="Reload").click()
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(page.locator(".rj-sync")).to_have_class(re.compile("ok"))
    # a final refusal's entry is gone and not sent again; a signed-out tablet's is sent after all
    stretch = 2 if kept else 1  # the Yes closed stretch 1
    current = re.compile(f"Stretch {stretch}.*current")
    expect(page.get_by_role("button", name=current)).to_be_visible()


@pytest.mark.console_errors_ok("the save is made to fail while offline")
def test_a_clock_started_offline_is_kept_and_sent_after_a_reload(page, judged):
    open_page(page, judged, "start")
    page.route("**/judge/draft/", lambda route: route.abort())
    page.get_by_role("button", name="Start clock").click()
    page.get_by_role("dialog").get_by_role("button", name="Start clock").click()
    expect(page.locator(".rj-sync")).to_contain_text("retrying")
    page.unroute("**/judge/draft/")
    page.reload()
    expect(page.get_by_role("button", name="Start clock")).to_have_count(0)
    expect(page.locator(".rj-sync")).to_have_class(re.compile("ok"))
    assert saved(judged.refresh())["clock"]["started_ms"]


@pytest.mark.console_errors_ok("the save is made to fail while offline")
def test_unsent_entries_that_lost_to_another_tablet_are_said_not_kept(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    page.route("**/judge/draft/", lambda route: route.abort())
    page.get_by_role("button", name="Yes, reached").first.click()
    expect(page.locator(".rj-sync")).to_contain_text("retrying")
    other = {**FRESH, "events": [{"seq": 1, "label": "Other tablet", "at": "other"}]}
    assert judged.put(other).status_code == 200
    page.unroute("**/judge/draft/")
    page.reload()
    expect(page.get_by_role("dialog")).to_contain_text("were not kept")


def keep_copy(page, judged, **copy):
    """What the tablet remembers of the run, then a reload."""
    log = {"v": 2, "start": {}, "clock": {}, "inputs": {}, "controls": {}, **copy}
    page.evaluate(
        "([k, v]) => sessionStorage.setItem(k, v)",
        [f"rcj-judge-log:{judged.run.pk}", json.dumps(log)],
    )
    page.reload()


def test_a_run_reset_and_restarted_at_once_drops_a_tablets_copy(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    staff_reset(judged)
    assert judged.advance().status_code == 200  # restarted at once, with no event logged
    events = [{"seq": n, "label": "Before the reset", "at": "old"} for n in (1, 2)]
    keep_copy(page, judged, events=events, acked=1)  # the second never reached the server
    expect(page.locator(".rj-sync")).to_have_class(re.compile("ok"))
    expect(page.get_by_role("dialog")).to_contain_text("were not kept")
    key = f"rcj-judge-log:{judged.run.pk}"
    assert page.evaluate("(k) => sessionStorage.getItem(k)", key) is None
    assert saved(judged.refresh())["events"] == []


@pytest.mark.console_errors_ok("the refused save is a 409 in the console")
def test_a_page_left_open_through_a_reset_saves_nothing_over_the_new_run(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    staff_reset(judged)
    assert judged.advance().status_code == 200
    page.get_by_role("button", name="Yes, reached").first.click()
    expect(page.get_by_role("dialog")).to_contain_text("Staff reset this run")
    assert saved(judged.refresh())["events"] == []


def test_a_reload_that_reads_the_run_before_a_save_lands_keeps_the_tap(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    events = [{"seq": 1, "label": "Just saved", "at": 1}]
    keep_copy(page, judged, events=events, acked=1)  # confirmed, not yet in what the page read
    expect(page.locator(".rj-sync")).to_have_class(re.compile("ok"))
    settled(page)
    assert [e["label"] for e in saved(judged.refresh())["events"]] == ["Just saved"]


def test_a_locked_run_says_a_tablets_unsent_entries_were_not_kept(page, judged):
    judged.started()
    judged.sign_both()
    assert judged.post("submit", {"log": LOG}).status_code == 200
    open_page(page, judged, "review")
    keep_copy(page, judged, events=[*LOG["events"], {"seq": 2, "at": "unsent"}], acked=1)
    expect(page.get_by_role("dialog")).to_contain_text("were not kept")


def test_a_score_reply_waits_while_a_button_is_held_down_so_the_tap_is_not_lost(page, judged):
    held = []
    page.route("**/judge/preview/", lambda route: held.append(route))
    with_flows(page, no_advance)
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    stepper = page.locator(".rj-tile-card .rj-stepper").first
    plus = stepper.get_by_role("button", name="One more")
    plus.hover()
    page.mouse.down()
    while not held:
        page.wait_for_timeout(50)
    with page.expect_response("**/judge/preview/"):
        held.pop().continue_()
    page.mouse.up()
    expect(stepper.locator(".rj-n")).to_have_text("1")
    page.unroute("**/judge/preview/")


def server_number(judged, controls=None, **inputs):
    """What the server says for a log that holds ``inputs`` and the answers ``controls`` (the rules
    decide, not the page)."""
    log = {**FRESH, "inputs": inputs, "controls": controls or {}}
    return str(judged.post("preview", {"log": log}).json()["score"])


def test_checkpoint_not_reached_raises_the_lack_of_progress_and_moves_on_and_reached_moves_on(
    page, judged
):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    before = settled(page)
    assert before == server_number(judged)
    stepper = page.locator(".rj-tile-card .rj-stepper").first
    expect(stepper.get_by_role("button", name="One more")).to_be_enabled()

    page.get_by_role("button", name="No, not reached").click()
    # the stretch is closed and the judge is on the next one; the question about the closed one stays
    expect(page.locator(".rj-strip")).to_contain_text("Stretch 1 closed")
    expect(page.get_by_role("button", name=re.compile("Stretch 2.*current"))).to_be_visible()
    expect(stepper.locator(".rj-n")).to_have_text("0")  # stretch 2's own count
    expect(score(page)).to_have_text(before)  # a stretch that was not reached counts no tiles

    page.locator(".rj-strip").get_by_role("button", name=re.compile("Undo")).click()
    expect(page.get_by_role("button", name=re.compile("Stretch 1.*current"))).to_be_visible()
    expect(page.locator(".rj-strip")).to_have_count(0)
    expect(score(page)).to_have_text(before)

    page.get_by_role("button", name="Yes, reached").first.click()
    expect(page.locator(".rj-strip")).to_contain_text("Stretch 1 closed")
    expect(page.get_by_role("button", name=re.compile("Stretch 2.*current"))).to_be_visible()
    reached = server_number(judged, controls={"reached": {"cp:1": True}})
    assert reached != before
    expect(score(page)).to_have_text(reached)


def test_under_an_at_least_rule_a_tap_moves_on_from_the_raised_number(page, judged):
    with_flows(page, no_advance)  # the judge stays on the stretch to see its number
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    stepper = page.locator(".rj-tile-card .rj-stepper").first
    page.get_by_role("button", name="No, not reached").click()
    expect(stepper.locator(".rj-n")).to_have_text("3")
    expect(page.get_by_text("At least 3 because the checkpoint was not reached")).to_be_visible()
    stepper.get_by_role("button", name="One more").click()  # more than the floor stays entered
    expect(stepper.locator(".rj-n")).to_have_text("4")
    expect(score(page)).to_have_text(server_number(judged, in_stretches={"cp:1": {"lop": 4}}))
    stepper.get_by_role("button", name="One less").click()
    expect(stepper.locator(".rj-n")).to_have_text("3")
    expect(stepper.get_by_role("button", name="One less")).to_be_disabled()


def test_a_check_that_is_not_correct_blocks_the_run_until_it_is_fixed(page, judged):
    open_page(page, judged, "start")
    advance = page.get_by_role("button", name=re.compile("start scoring"))
    page.get_by_role("button", name="Confirm all").click()
    expect(advance).to_be_enabled()

    page.get_by_role("button", name="Undo").first.click()
    page.get_by_role("button", name="Not correct…").first.click()
    page.get_by_role("button", name=re.compile("different from the team")).click()
    expect(page.get_by_text("The run is blocked")).to_be_visible()
    expect(advance).to_be_disabled()


def test_the_pages_fit_a_phone_and_every_target_is_big_enough(page, judged):
    """The tablets are in test_rescue_judge_responsive.py; a phone has its own arrangement."""
    name = "phone"
    judged.started(FRESH)
    page.set_viewport_size({"width": 390, "height": 844})
    for page_name in ("start", "scoring", "review"):
        open_page(page, judged, page_name)
        laid_out(page)
        wide = page.evaluate(
            "document.documentElement.scrollWidth - document.documentElement.clientWidth"
        )
        assert wide <= 0, f"{name} {page_name}: the page scrolls sideways by {wide}px"
        small = page.evaluate(
            """() => [...document.querySelectorAll('#judge-app button, #judge-app a.rj-btn')]
              .filter((n) => n.offsetParent !== null)
              .map((n) => {
                const r = n.getBoundingClientRect();
                const icon = n.matches('.rj-sq, .rj-icon, .rj-dot, .rj-x');
                const floor = n.matches('.rj-x') ? 36 : n.matches('.rj-secondary, .rj-link') ? 40 : 44;  // a row's remove button is as high as its 36 px row
                return [(n.getAttribute('aria-label') || n.textContent).trim().slice(0, 30), r.width, r.height, floor, icon];
              })
              .filter(([, w, h, floor, icon]) => h < floor - 0.5 || (icon && w < floor - 0.5) || (!icon && w < 24))"""
        )
        assert small == [], f"{name} {page_name}: targets under 44px (40px if secondary): {small}"


def test_design_mode_draws_each_tile_at_its_pixel_place_and_size_and_inert(page, judged):
    """The designer draws the same renderer in design mode: a tile is at the x, y, w, h it carries (reference
    px, the grid's top left is the origin), and no tile body takes a tap (the designer's overlay does)."""
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    boxes = page.evaluate(
        """() => {
          const holder = document.createElement('div');
          holder.id = 'design-holder';
          document.body.prepend(holder);
          const bundle = JSON.parse(document.getElementById('judge-bundle').textContent);
          delete bundle.run;
          const view = RCJJudge.Renderer.create(holder, { bundle, mode: 'design', device: 'land' });
          view.setPage('scoring');
          view.setZoom('full');
          const grid = holder.querySelector('.rj-grid').getBoundingClientRect();
          return [...holder.querySelectorAll('.rj-tile')].map((n) => {
            const r = n.getBoundingClientRect();
            return [n.dataset.ref, [Number(n.dataset.x), Number(n.dataset.y), Number(n.dataset.w), Number(n.dataset.h)],
              [r.left - grid.left, r.top - grid.top, r.width, r.height].map(Math.round),
              getComputedStyle(n.firstElementChild).pointerEvents];
          });
        }"""
    )
    assert {ref for ref, *_ in boxes} >= {"f:sc_map", "f:sc_clock", "f:sc_runctl", "g:sc_stretch"}
    for ref, data, drawn, pointer in boxes:
        assert drawn == data, ref
        assert pointer == "none", ref


def test_no_show_asks_first_and_then_locks_the_run_with_the_limit_as_its_time(page, judged):
    open_page(page, judged, "start")
    page.get_by_role("button", name="No show").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("Mark No show?")
    dialog.get_by_role("button", name="Cancel").click()
    assert judged.refresh().status == RescueRun.Status.PENDING  # a refusal changes nothing

    page.get_by_role("button", name="No show").click()
    page.get_by_role("dialog").get_by_role("button", name="Mark No show").click()
    page.wait_for_url(lambda url: "/judge/start/" not in url, timeout=10000)
    run = judged.refresh()
    assert run.status == RescueRun.Status.NO_SHOW and run.score == 0
    assert run.time_seconds == time_limit(run.stage_id)


def test_a_rule_on_a_maze_counter_draws_and_its_answer_clears_without_a_stretch(page, judged):
    """A Maze has no stretches: a set or at-least rule on a count must not need one."""
    maze_world(judged)
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    cleared = page.evaluate(
        """() => {
          const b = JSON.parse(document.getElementById('judge-bundle').textContent);
          b.controls = { restart: { label: 'Restarted', per: 'run' } };
          b.inputs = { lops: { label: 'Lack of progress', type: 'count' } };
          b.score_rules = [{ scope: 'run', input: 'lops', op: 'at_least', value: 3,
                             if: { is: { answer: 'restart' }, value: 'yes' } }];
          b.screen.blocks = [{ id: 'x', kind: 'counter', label: 'Lack of progress', link: { input: 'lops' } }];
          b.screen.groups = [];
          const s = { controls: { restart: { run: true } }, inputs: {}, clock: {}, events: [], ui: {} };
          const ctx = { b, s, design: false, ro: false, nowMs: () => Date.now() };
          const html = RCJJudge.blocks.blockTile(ctx, 'x');
          const change = RCJJudge.Model.tap(b, s, { type: 'clear-answer', id: 'restart', round: '' }, 'scoring').change;
          return [html.includes('by the answer to “Restarted”') || html.includes('from the answer to “Restarted”'), change.label];
        }"""
    )
    assert cleared == [True, "Restarted: answer cleared"]


def test_the_scoring_page_offers_start_clock_until_it_runs_and_asks_first(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    start = page.get_by_role("button", name="Start clock")
    expect(start).to_be_visible()
    start.click()
    page.get_by_role("dialog").get_by_role("button", name="Not yet").click()
    expect(start).to_be_visible()  # a refusal starts nothing

    start.click()
    page.get_by_role("dialog").get_by_role("button", name="Start clock").click()
    expect(page.get_by_role("button", name="Start clock")).to_have_count(0)
    expect(page.get_by_text(re.compile(r"Saved"))).to_be_visible()
    for _ in range(40):  # the draft goes out about a second after the tap
        if saved(judged.refresh()).get("clock", {}).get("started_ms"):
            break
        page.wait_for_timeout(250)
    assert saved(judged.refresh())["clock"]["started_ms"]


CRAFTED = """(() => {
  const bundle = JSON.parse(document.getElementById('judge-bundle').textContent);
  const l = bundle.screen.layouts;
  %s
  const holder = document.createElement('div');
  holder.style.width = '%spx';
  document.body.prepend(holder);
  const view = RCJJudge.Renderer.create(holder, { bundle, mode: 'judge', state: { start: { checks: {} } } });
  view.setPage('%s');
  return holder;
})()"""


def crafted(page, setup="", width=1280, name="scoring"):
    """The renderer drawn in a holder of ``width`` px with the bundle changed by ``setup``."""
    return page.evaluate_handle(CRAFTED % (setup, width, name))


@pytest.mark.parametrize(
    ("width", "height", "device"),
    [
        (1280, 800, "land"),
        (800, 800, "land"),
        (799, 800, "port"),
        (820, 1180, "port"),
        (600, 900, "port"),
        (599, 900, "phone"),
        (390, 844, "phone"),
        (844, 390, "phone"),  # a phone held sideways is too low for a tablet's one window
        (1024, 540, "land"),  # a small tablet in a browser
    ],
)
def test_the_device_is_picked_from_the_window(page, judged, width, height, device):
    judged.started(FRESH)
    page.set_viewport_size({"width": width, "height": height})
    open_page(page, judged, "scoring")
    assert page.evaluate("document.querySelector('.rj-grid').dataset.device") == device


def test_a_device_with_no_arrangement_stacks_the_landscape_tiles(page, judged):
    judged.started(FRESH)
    page.set_viewport_size({"width": 500, "height": 900})
    open_page(page, judged, "scoring")
    holder = crafted(page, "delete l.scoring.phone; delete l.scoring.port;", width=500)
    tiles = holder.evaluate(
        """h => [h.querySelector('.rj-grid').dataset.stacked, Number(h.querySelector('.rj-grid').dataset.flow),
          ...[...h.querySelectorAll('.rj-grid > .rj-tile')].map((n) => [n.dataset.x, n.dataset.y, n.dataset.w, n.dataset.h].map(Number))]"""
    )
    stacked, width, *boxes = tiles
    assert stacked == "1"
    assert all(x == 0 and w == width for x, _, w, _ in boxes)
    assert all(a[1] + a[3] <= b[1] for a, b in pairwise(boxes)), "the stack has tiles on each other"


def test_a_last_round_group_is_drawn_only_on_the_last_stretch(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    drawn = page.evaluate(
        """() => {
          const bundle = JSON.parse(document.getElementById('judge-bundle').textContent);
          const g = bundle.screen.groups.find((x) => x.id === 'sc_last');
          const rounds = RCJJudge.Model.rounds(bundle);
          rounds.forEach((r, i) => { r.zone = i === rounds.length - 1; });  // the evacuation zone is in the last stretch
          const holder = document.createElement('div');
          holder.style.width = '1280px';
          document.body.prepend(holder);
          const out = [];
          for (const r of [rounds[0], rounds[rounds.length - 1]]) {
            const view = RCJJudge.Renderer.create(holder, { bundle, mode: 'judge', state: { start: { checks: {} }, round: r.id } });
            view.setPage('scoring');
            out.push(!!holder.querySelector(`[data-ref="g:${g.id}"]`));
          }
          return out;
        }"""
    )
    assert drawn == [False, True]


def test_review_lists_what_was_placed_on_scoring_for_any_device(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "review")
    titles = page.evaluate(
        """() => {
          const bundle = JSON.parse(document.getElementById('judge-bundle').textContent);
          const l = bundle.screen.layouts.scoring;
          const g = bundle.screen.groups.find((x) => x.id !== 'sc_last' && x.members.length);
          l.land = l.land.filter((t) => t.ref !== `g:${g.id}`);
          l.phone = [...(l.phone || []), { ref: `g:${g.id}`, x: 0, y: 2000, w: 382, h: 120 }];
          const holder = document.createElement('div');
          holder.style.width = '1280px';
          document.body.prepend(holder);
          const view = RCJJudge.Renderer.create(holder, { bundle, mode: 'judge', state: { start: { checks: {} }, signatures: {}, ui: {} } });
          view.setPage('review');
          return [g.label, [...holder.querySelectorAll('.rj-grp h3 span')].map((n) => n.textContent)];
        }"""
    )
    assert titles[0] in titles[1]


def test_library_mode_draws_no_not_linked_notes_or_marks(page, judged):
    """A template links nothing (D109): the same unlinked block is flagged without the flag only."""
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    found = page.evaluate(
        """() => {
          const bundle = JSON.parse(document.getElementById('judge-bundle').textContent);
          delete bundle.run;
          bundle.screen.blocks.forEach((b) => { if (b.kind !== 'text') delete b.link; });
          const draw = (library) => {
            const holder = document.createElement('div');
            document.body.prepend(holder);
            const view = RCJJudge.Renderer.create(holder, { bundle, mode: 'design', device: 'land', library });
            view.setPage('scoring');
            const out = [
              [...holder.querySelectorAll('.rj-note')].filter((n) => n.textContent.includes('Not linked')).length,
              holder.querySelectorAll('.is-unlinked').length,
            ];
            holder.remove();
            return out;
          };
          return [draw(false), draw(true)];
        }"""
    )
    plain, library = found
    assert plain[0] > 0 and plain[1] > 0
    assert library == [0, 0]


@pytest.mark.parametrize(("width", "side_by_side"), [(333, False), (900, True)])
def test_a_group_puts_its_blocks_side_by_side_in_a_wide_tile_and_stacks_them_in_a_narrow_one(
    page, judged, width, side_by_side
):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    holder = crafted(page, f"l.scoring.land.find((t) => t.ref === 'g:sc_stretch').w = {width};")
    tops = holder.evaluate(
        """h => [...h.querySelectorAll('[data-ref="g:sc_stretch"] .rj-flow > .rj-el')]
          .map((n) => Math.round(n.getBoundingClientRect().top))"""
    )
    assert len(tops) >= 2
    assert (len(set(tops)) == 1) is side_by_side, tops


def test_a_group_needs_less_height_when_it_is_wide_and_the_measure_is_the_tiles_own_content_height(
    page, judged
):
    """Renderer.measureGroup draws the group as its tile does: wide, the blocks sit side by side, so it is shorter, and
    its number is the height of the content of a real tile of that width."""
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    found = page.evaluate(
        """() => {
          const bundle = JSON.parse(document.getElementById('judge-bundle').textContent);
          delete bundle.run;
          const [wide, narrow] = [700, 248].map((w) => RCJJudge.Renderer.measureGroup(bundle, 'sc_stretch', w));
          const holder = document.createElement('div');
          document.body.prepend(holder);
          const view = RCJJudge.Renderer.create(holder, { bundle, mode: 'design', device: 'land' });
          view.setPage('scoring');
          view.setZoom('full');
          const tile = holder.querySelector('[data-ref="g:sc_stretch"]');
          const real = [700, 248].map((w) => {
            tile.style.width = w + 'px';
            tile.style.height = 'auto';  // as tall as its content
            return Math.ceil(tile.getBoundingClientRect().height);
          });
          return { wide, narrow, real };
        }"""
    )
    assert found["wide"] < found["narrow"]
    assert [found["wide"], found["narrow"]] == found["real"]


@pytest.mark.console_errors_ok("the refused save is a 409 in the console")
def test_a_save_refused_as_not_started_sends_the_judge_to_start(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    body = '{"error": "not_started", "message": "This run is Not started."}'
    page.route(
        "**/judge/draft/",
        lambda route: route.fulfill(status=409, content_type="application/json", body=body),
    )
    page.get_by_role("button", name="Yes, reached").first.click()
    page.get_by_role("dialog").get_by_role("button", name="Go to Start").click()
    page.wait_for_url("**/judge/start/")
