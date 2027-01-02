"""The judge pages' JavaScript: taps on the map, the server's number, what a reload keeps, a blocked
start check and the renderer's tiles. What the server does with a log is tested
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
    maze_world,
    new_run,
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


def wait_saved(page, judged, ready):
    """The draft goes out about a second after a tap."""
    for _ in range(40):
        if ready(saved(judged.refresh())):
            return
        page.wait_for_timeout(250)
    raise AssertionError(f"the draft never arrived: {saved(judged.run)}")


def staff_reset(judged):
    run = judged.refresh()
    status_change(run, RescueRun.Status.PENDING)


def keep_copy(page, judged, **copy):
    """What the tablet remembers of the run, then a reload."""
    log = {"v": 2, "start": {}, "clock": {}, "inputs": {}, "controls": {}, **copy}
    page.evaluate(
        "([k, v]) => sessionStorage.setItem(k, v)",
        [f"rcj-judge-log:{judged.run.pk}", json.dumps(log)],
    )
    page.reload()


def server_number(judged, **inputs):
    """What the server says for a log that holds ``inputs`` (the rules decide, not the page)."""
    log = {**FRESH, "inputs": inputs, "controls": {}}
    return str(judged.post("preview", {"log": log}).json()["score"])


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


def test_the_start_page_blocks_on_a_wrong_check_and_marks_a_no_show_after_asking(page, judged):
    open_page(page, judged, "start")
    advance = page.get_by_role("button", name=re.compile("start scoring"))
    page.get_by_role("button", name="Confirm all").click()
    expect(advance).to_be_enabled()

    page.get_by_role("button", name="Undo").first.click()
    page.get_by_role("button", name="Not correct…").first.click()
    page.get_by_role("button", name=re.compile("different from the team")).click()
    expect(page.get_by_text("The run is blocked")).to_be_visible()
    expect(advance).to_be_disabled()
    # No show asks first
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


def test_a_line_runs_scoring_from_the_clock_to_the_captains_read_only_map(page, judged):
    # clock
    straight_map(judged)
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
    wait_saved(page, judged, lambda log: log.get("clock", {}).get("started_ms"))
    # tick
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
    # redo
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
    # review
    tile(page, "Speed bump").click()
    page.get_by_role("button", name="End of run").click()
    page.get_by_role("dialog").get_by_role("button", name="End of run").click()
    wait_saved(page, judged, lambda log: log.get("clock", {}).get("seconds") is not None)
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


def test_a_line_maps_tiles_keep_taps_a_floor_and_open_their_lists(page, judged):
    # a score reply that arrives while a button is held, then the floor of an at-least rule
    with_flows(page, no_advance)  # the judge stays on the stretch to see its number
    held = []
    page.route("**/judge/preview/", lambda route: held.append(route))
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
    new_run(judged)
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
    # a tile passed in two directions
    expect(page.locator(".rj-sync")).to_have_class(
        re.compile("ok")
    )  # nothing left to send before the map changes
    settled(page)  # the score is asked for after the save: on the new map it would be refused
    page.unroute_all()
    dead_end_map(judged)
    new_run(judged)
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
    # in one call: the page redraws when its fonts arrive, and a box read between two calls is gone
    page.wait_for_function(
        """() => {
          const centre = (s) => {
            const r = document.querySelector(s)?.getBoundingClientRect();
            return r?.width ? [r.x + r.width / 2, r.y + r.height / 2] : null;
          };
          const button = centre('#judge-app [data-a="tile"][aria-label^="Speed bump"]');
          const under = centre('#judge-app .med-tile[data-x="1"][data-y="0"]');
          return button && under && button.every((v, i) => Math.abs(v - under[i]) < 2);
        }"""
    )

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


def test_a_maze_tile_opens_its_entry_and_a_type_named_with_markup_is_only_text(page, judged):
    # a lone blue tile and a lone victim are not ticked by the tap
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
    # an element type's name is free text that every judge's tablet draws as a tile label and a button
    name = '<img src=x onerror="window.__xss=1">'

    def rename(bundle):
        for row in bundle["map"]["rows"]:
            if row["type"] == "phi":
                row["name"] = name

    with_flows(page, rename)
    new_run(judged)
    open_page(page, judged, "scoring")
    victim = tile(page, "<img")
    expect(victim).to_have_count(1)
    victim.click()
    expect(page.get_by_role("dialog")).to_contain_text(name)
    assert page.locator("img[src='x']").count() == 0
    assert page.evaluate("window.__xss") is None


#: A refused draft save: status, body, and whether the tablet keeps its copy.
REFUSALS = [
    (409, '{"error": "captain_signed", "message": "The captain has signed."}', False),
    (409, '{"error": "moved", "message": "Another tablet wrote. Reload."}', False),
    (401, '{"error": "Sign in first."}', True),
]


def refusing(status, body):
    return lambda route: route.fulfill(status=status, content_type="application/json", body=body)


@pytest.mark.console_errors_ok("saves are refused (409, 401) and made to fail while offline")
def test_the_tablets_copy_against_refused_offline_reset_and_locked_saves(page, judged):
    # a refused save offers a reload; only a final refusal drops the tablet's copy
    for status, body, kept in REFUSALS:
        new_run(judged)
        open_page(page, judged, "scoring")
        page.route("**/judge/draft/", refusing(status, body))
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
    # refused as Not started
    new_run(judged)
    open_page(page, judged, "scoring")
    body = '{"error": "not_started", "message": "This run is Not started."}'
    page.route(
        "**/judge/draft/",
        lambda route: route.fulfill(status=409, content_type="application/json", body=body),
    )
    page.get_by_role("button", name="Yes, reached").first.click()
    page.get_by_role("dialog").get_by_role("button", name="Go to Start").click()
    page.wait_for_url("**/judge/start/")
    page.unroute("**/judge/draft/")
    # a clock started offline
    new_run(judged, log=None)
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
    # unsent entries that lost to another tablet
    new_run(judged)
    open_page(page, judged, "scoring")
    page.route("**/judge/draft/", lambda route: route.abort())
    page.get_by_role("button", name="Yes, reached").first.click()
    expect(page.locator(".rj-sync")).to_contain_text("retrying")
    other = {**FRESH, "events": [{"seq": 1, "label": "Other tablet", "at": "other"}]}
    assert judged.put(other).status_code == 200
    page.unroute("**/judge/draft/")
    page.reload()
    expect(page.get_by_role("dialog")).to_contain_text("were not kept")
    # reset and restarted at once
    new_run(judged)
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
    # a page left open through a reset
    new_run(judged)
    open_page(page, judged, "scoring")
    staff_reset(judged)
    assert judged.advance().status_code == 200
    page.get_by_role("button", name="Yes, reached").first.click()
    expect(page.get_by_role("dialog")).to_contain_text("Staff reset this run")
    assert saved(judged.refresh())["events"] == []
    # a reload before a save lands
    new_run(judged)
    open_page(page, judged, "scoring")
    events = [{"seq": 1, "label": "Just saved", "at": 1}]
    keep_copy(page, judged, events=events, acked=1)  # confirmed, not yet in what the page read
    expect(page.locator(".rj-sync")).to_have_class(re.compile("ok"))
    settled(page)
    assert [e["label"] for e in saved(judged.refresh())["events"]] == ["Just saved"]
    # reset to Not started
    new_run(judged)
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
    # a locked run
    new_run(judged, LOG)
    judged.sign_both()
    assert judged.post("submit", {"log": LOG}).status_code == 200
    open_page(page, judged, "review")
    keep_copy(page, judged, events=[*LOG["events"], {"seq": 2, "at": "unsent"}], acked=1)
    expect(page.get_by_role("dialog")).to_contain_text("were not kept")


DEVICES = [
    (1280, 800, "land"),
    (800, 800, "land"),
    (799, 800, "port"),
    (820, 1180, "port"),
    (600, 900, "port"),
    (599, 900, "phone"),
    (390, 844, "phone"),
    (844, 390, "phone"),  # a phone held sideways is too low for a tablet's one window
    (1024, 540, "land"),  # a small tablet in a browser
]


def test_the_renderer_places_groups_and_measures_tiles_for_every_device(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    # design mode draws each tile at its pixel place and size, inert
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
    # a Maze has no stretches: a set or at-least rule on a count must not need one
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
    # a last-round group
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
    # a template links nothing (D109)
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
    # blocks side by side in a wide tile, stacked in a narrow one
    for width, side_by_side in ((333, False), (900, True)):
        holder = crafted(page, f"l.scoring.land.find((t) => t.ref === 'g:sc_stretch').w = {width};")
        tops = holder.evaluate(
            """h => [...h.querySelectorAll('[data-ref="g:sc_stretch"] .rj-flow > .rj-el')]
              .map((n) => Math.round(n.getBoundingClientRect().top))"""
        )
        assert len(tops) >= 2
        assert (len(set(tops)) == 1) is side_by_side, tops
    # measureGroup is the content height of a real tile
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
    # a fixed tile holds exactly its measured content, and the map leaves no empty strip
    for ref, width in (("f:sc_clock", 336), ("f:sc_stretches", 336), ("f:sc_map", 672)):
        found = page.evaluate(
            """([ref, width]) => {
              const bundle = JSON.parse(document.getElementById('judge-bundle').textContent);
              delete bundle.run;
              const measured = RCJJudge.Renderer.measureGroup(bundle, ref, width);
              const holder = document.createElement('div');
              document.body.prepend(holder);
              const view = RCJJudge.Renderer.create(holder, { bundle, mode: 'design', device: 'land' });
              view.setPage('scoring');
              view.setZoom('full');
              const tile = holder.querySelector(`[data-ref="${ref}"]`);
              const body = tile.firstElementChild;
              const size = (h) => { tile.style.width = width + 'px'; tile.style.height = h + 'px'; tile.style.setProperty('--th', h + 'px'); };
              size(measured);
              const holds = body.scrollHeight - body.clientHeight;
              const map = body.querySelector('.rj-mapscroll');
              const strip = map ? body.getBoundingClientRect().bottom - map.getBoundingClientRect().bottom : 0;
              const play = !!body.querySelector('.rj-icon');
              size(measured - 8);
              return { measured, holds, strip, play, short: body.scrollHeight - body.clientHeight };
            }""",
            [ref, width],
        )
        assert found["measured"] > 0 and found["holds"] <= 1, found
        assert found["strip"] <= 1, found  # the map ends where its tile does
        if ref != "f:sc_map":  # the map is fitted into a lower tile, it does not get cut off
            assert found["short"] > 1, found  # the measure is no more than the content needs
        assert found["play"] is (ref == "f:sc_clock"), found
    # Review lists what was placed on Scoring for any device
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
    # a device with no arrangement stacks the landscape tiles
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
    # the device is picked from the window
    for width, height, device in DEVICES:
        page.set_viewport_size({"width": width, "height": height})
        page.reload()
        expect(page.locator("#judge-app .rj-grid")).to_have_attribute("data-device", device)
