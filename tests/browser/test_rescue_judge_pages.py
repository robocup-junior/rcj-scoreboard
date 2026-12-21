"""The judge pages' JavaScript: taps on the map, the server's number, what a reload keeps, a blocked
start check, and the layout on a tablet and a phone. What the server does with a log is tested
beside the views (rescue/tests/test_judge_views.py); nothing here checks a score by itself."""

import re
from itertools import pairwise

import pytest
from playwright.sync_api import expect

from rescue.models import RescueRun
from rescue.rules.service import time_limit
from rescue.tests.judge_views_helpers import saved
from rescue.tests.line_map_helpers import line_doc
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
    page.get_by_role("button", name="No, not reached").click()  # a new edit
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
        for chips in bundle["map"]["chips"].values():
            for chip in chips:
                if chip["type"] == "phi":
                    chip["name"] = name

    with_flows(page, rename)
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    victim = tile(page, "<img")
    expect(victim).to_have_count(1)
    victim.click()
    expect(page.get_by_role("dialog")).to_contain_text(name)
    assert page.locator("img[src='x']").count() == 0
    assert page.evaluate("window.__xss") is None


def test_the_tablets_copy_does_not_come_back_when_staff_reset_the_run(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    page.get_by_role("button", name="Yes, reached").first.click()
    sync = page.locator(".rj-sync")
    expect(sync).to_have_class(
        re.compile("ok")
    )  # the server has it: only the tablet's copy is left
    # someone else finished the run and staff reset it to Not started: the server's draft is empty
    run = judged.refresh()
    run.status, run.judge_log = RescueRun.Status.PENDING, {}
    run.save()

    open_page(page, judged, "start")  # the tablet's copy has the checks done; the server's is empty
    expect(page.get_by_role("button", name="Confirm all")).to_be_visible()
    expect(page.get_by_role("button", name=re.compile("start scoring"))).to_be_disabled()


@pytest.mark.console_errors_ok("the refused save is a 409 in the console")
def test_a_refused_save_drops_the_tablets_copy_so_a_reload_carries_on_from_the_server(page, judged):
    """The server refuses entries sent after the captain signed (a second tab); retrying cannot fix that."""
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    page.route(
        "**/judge/draft/",
        lambda route: route.fulfill(
            status=409,
            content_type="application/json",
            body='{"error": "captain_signed", "message": "The captain has signed."}',
        ),
    )
    page.get_by_role("button", name="Yes, reached").first.click()
    expect(page.locator(".rj-sync")).to_contain_text("Reload")
    page.unroute("**/judge/draft/")
    page.reload()
    expect(page.locator(".rj-sync")).to_have_class(re.compile("ok"))
    expect(page.get_by_role("button", name="Yes, reached").first).to_have_attribute(
        "aria-pressed", "false"
    )  # the refused entry is gone, not sent again


def server_number(judged, **inputs):
    """What the server says for a log that holds ``inputs`` (the rules decide, not the page)."""
    log = {**FRESH, "inputs": inputs}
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
    # the starter's rule raised stretch 1's lack of progress to at least 3
    expect(score(page)).to_have_text(server_number(judged, in_stretches={"cp:1": {"lop": 3}}))
    assert score(page).inner_text() != before

    page.locator(".rj-strip").get_by_role("button", name=re.compile("Undo")).click()
    expect(page.get_by_role("button", name=re.compile("Stretch 1.*current"))).to_be_visible()
    expect(page.locator(".rj-strip")).to_have_count(0)
    expect(score(page)).to_have_text(before)

    page.get_by_role("button", name="Yes, reached").first.click()
    expect(page.locator(".rj-strip")).to_contain_text("Stretch 1 closed")
    expect(page.get_by_role("button", name=re.compile("Stretch 2.*current"))).to_be_visible()
    expect(score(page)).to_have_text(before)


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


@pytest.mark.parametrize(
    ("size", "name"),
    [({"width": 1280, "height": 800}, "tablet"), ({"width": 390, "height": 844}, "phone")],
)
def test_the_pages_fit_the_screen_and_every_target_is_big_enough(page, judged, size, name):
    judged.started(FRESH)
    page.set_viewport_size(size)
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
                const z = Number((n.closest('.rj-scr') || document.body).style.getPropertyValue('--z')) || 1;  // the screen is scaled
                const r = { width: n.getBoundingClientRect().width / z, height: n.getBoundingClientRect().height / z };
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
        """h => [h.querySelector('.rj-grid').dataset.stacked, Number(h.querySelector('.rj-grid').style.width.slice(0, -2)),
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
          bundle.screen.chips.forEach((c) => { delete c.link; });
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


FRAME_CHECK = """() => {
  const rect = (n) => n.getBoundingClientRect();
  const scr = rect(document.querySelector('#judge-app .rj-scr'));
  const tiles = [...document.querySelectorAll('#judge-app .rj-grid > .rj-tile')].map((n) => [n.dataset.ref, rect(n)]);
  const overlaps = [];
  tiles.forEach(([a, p], i) => tiles.slice(i + 1).forEach(([b, q]) => {
    if (p.left < q.right - 0.5 && q.left < p.right - 0.5 && p.top < q.bottom - 0.5 && q.top < p.bottom - 0.5) overlaps.push([a, b]);
  }));
  const next = document.querySelector('#judge-app .rj-next .rj-btn');
  const small = [...document.querySelectorAll('#judge-app .rj-scr button, #judge-app .rj-scr a.rj-btn')]
    .filter((n) => n.offsetHeight >= 44 && n.offsetParent !== null && rect(n).height < 36)
    .map((n) => [(n.getAttribute('aria-label') || n.textContent).trim().slice(0, 30), Math.round(rect(n).height)]);
  const doc = document.documentElement;
  return {
    inside: [scr.left, scr.right, scr.bottom, innerWidth, innerHeight].map(Math.round),
    sideways: doc.scrollWidth - doc.clientWidth,
    scrolls: doc.scrollHeight - innerHeight,
    nextBottom: next ? rect(next).bottom : null,
    overlaps, small,
  };
}"""


@pytest.mark.parametrize(
    "size",
    [
        {"width": 1024, "height": 768},
        {"width": 1180, "height": 820},
        {"width": 820, "height": 1180},
    ],
    ids=["1024x768", "1180x820", "820x1180"],
)
@pytest.mark.parametrize("name", ["scoring", "review"])
def test_the_judge_screen_fits_a_tablet_and_no_tile_is_on_another(page, judged, size, name):
    """The screen is the reference frame scaled to the window: inside it, nothing on a tablet scrolls (the Review
    page's signing starts under its fold), no tile covers another and a 44 px control is at least 36 px on screen."""
    judged.started(FRESH)
    page.set_viewport_size(size)
    open_page(page, judged, name)
    if name == "review":
        settled(page)
    laid_out(page)
    found = page.evaluate(FRAME_CHECK)
    left, right, bottom, width, height = found["inside"]
    assert left >= 0 and right <= width and bottom <= height, (
        f"the screen leaves the window: {found}"
    )
    assert found["sideways"] <= 0, found
    if name == "scoring":
        assert found["scrolls"] <= 0, f"the page scrolls: {found}"
    else:
        assert found["nextBottom"] <= height, f"Next: sign is under the fold: {found}"
    assert found["overlaps"] == [], found
    assert found["small"] == [], found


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
