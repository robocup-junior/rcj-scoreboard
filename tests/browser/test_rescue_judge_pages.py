"""The judge pages' JavaScript: taps on the map, the server's number, what a reload keeps, a blocked
start check, and the layout on a tablet and a phone. What the server does with a log is tested
beside the views (rescue/tests/test_judge_views.py); nothing here checks a score by itself."""

import re

import pytest
from django.conf import settings
from django.test import Client
from playwright.sync_api import expect

from rescue.constants import RESCUE_STAGE_TYPE_MAZE
from rescue.models import RescueRun, RunPerson
from rescue.rules.service import time_limit
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.judge_views_helpers import JudgedRun, judge_url, saved
from rescue.tests.line_map_helpers import line_doc
from rescue.tests.maze_map_editor_helpers import maze_document
from rescue.tests.views_helpers import _run_stage

#: What the judge has entered when a test starts: the checks done, the clock not started.
FRESH = {
    "v": 2,
    "start": {"checks": {"name": "ok", "team": "ok", "robot": "ok"}},
    "clock": {},
    "inputs": {},
    "controls": {},
    "events": [],
}


@pytest.fixture
def judged(db, context, live_server):
    """A Line run (the map with two checkpoints) with the judge's page signed in."""
    world = JudgedRun(Client())
    cookie = world.client.cookies[settings.SESSION_COOKIE_NAME].value
    context.add_cookies(
        [{"name": settings.SESSION_COOKIE_NAME, "value": cookie, "url": live_server.url}]
    )
    return world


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


def open_page(page, world, name):
    page.goto(judge_url(name, world.stage, world.run))
    expect(page.locator("#judge-app .rj")).to_be_visible()


def score(page):
    return page.locator("[data-score]").first


def settled(page):
    """The server's number, once it has answered (not "…" or the dash)."""
    expect(score(page)).to_have_text(re.compile(r"^-?\d+$"))
    return score(page).inner_text()


def tile(page, name):
    """The map tile whose elements are called ``name`` (the tap target over the picture)."""
    return page.locator(f'[data-a="tile"][aria-label^="{name}"]')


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


def maze_world(world):
    """The run becomes a Maze run: a blue tile and, on another tile, a victim on its north wall."""
    stage = _run_stage(
        world.tournament, stage_type=RESCUE_STAGE_TYPE_MAZE, league=world.stage.league
    )
    world.stage = stage
    world.map = RescueMapFactory(
        stage=stage,
        definition=maze_document(
            size=(3, 1, 1), placed=[("blue", 1, 0, 0), ("phi", 2, 0, 0, "north")]
        ),
    )
    world.run = RescueRunFactory(stage=stage, map=world.map, team=world.team)
    RunPerson.objects.create(run=world.run, user=world.judge, role="rescue.judge")


def test_a_lone_blue_tile_and_a_lone_victim_open_their_entry_and_are_not_ticked_by_the_tap(
    page, judged
):
    maze_world(judged)
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    blue = tile(page, "Blue tile")
    blue.click()
    expect(blue.locator(".rj-box")).to_have_count(0)  # counts are entered, not ticked
    visits = page.get_by_role("dialog").get_by_role("button", name="One more: Visit")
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


def server_number(judged, **inputs):
    """What the server says for a log that holds ``inputs`` (the rules decide, not the page)."""
    log = {**FRESH, "inputs": inputs}
    return str(judged.post("preview", {"log": log}).json()["score"])


def test_checkpoint_not_reached_raises_the_lack_of_progress_and_reached_takes_it_back(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    before = settled(page)
    assert before == server_number(judged)
    stepper = page.locator(".rj-tile-card .rj-stepper").first
    expect(stepper.get_by_role("button", name="One more")).to_be_enabled()

    page.get_by_role("button", name="No, not reached").click()
    expect(page.get_by_text("Robot moved on to the next checkpoint")).to_be_visible()
    # the starter's rule raises the stretch's lack of progress to at least 3: shown, with the reason
    expect(stepper.locator(".rj-n")).to_have_text("3")
    expect(stepper.get_by_role("button", name="One less")).to_be_disabled()
    expect(page.get_by_text("At least 3 because the checkpoint was not reached")).to_be_visible()
    expect(score(page)).to_have_text(server_number(judged, in_stretches={"cp:1": {"lop": 3}}))
    assert score(page).inner_text() != before

    page.get_by_role("button", name="Yes, reached").first.click()
    expect(stepper.locator(".rj-n")).to_have_text("0")  # Yes moved on to stretch 2; it is open
    page.get_by_role("button", name="Stretch 1").click()
    expect(page.locator(".rj-tile-card .rj-stepper .rj-n").first).to_have_text("0")
    expect(stepper.get_by_role("button", name="One more")).to_be_disabled()  # Yes made it final
    expect(page.get_by_text("Final: the checkpoint was reached")).to_be_visible()
    expect(score(page)).to_have_text(before)


def test_under_an_at_least_rule_a_tap_moves_on_from_the_raised_number(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    stepper = page.locator(".rj-tile-card .rj-stepper").first
    page.get_by_role("button", name="No, not reached").click()
    expect(stepper.locator(".rj-n")).to_have_text("3")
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
        page.wait_for_timeout(300)
        wide = page.evaluate(
            "document.documentElement.scrollWidth - document.documentElement.clientWidth"
        )
        assert wide <= 0, f"{name} {page_name}: the page scrolls sideways by {wide}px"
        small = page.evaluate(
            """() => [...document.querySelectorAll('#judge-app button, #judge-app a.rj-btn')]
              .filter((n) => n.offsetParent !== null)
              .map((n) => {
                const r = n.getBoundingClientRect();
                const icon = n.matches('.rj-sq, .rj-icon, .rj-dot');
                const floor = n.matches('.rj-secondary, .rj-link') ? 40 : 44;
                return [(n.getAttribute('aria-label') || n.textContent).trim().slice(0, 30), r.width, r.height, floor, icon];
              })
              .filter(([, w, h, floor, icon]) => h < floor - 0.5 || (icon && w < floor - 0.5) || (!icon && w < 24))"""
        )
        assert small == [], f"{name} {page_name}: targets under 44px (40px if secondary): {small}"


def test_design_mode_draws_the_grid_with_rows_of_exactly_56_px_and_inert_tiles(page, judged):
    """The designer draws the same renderer in design mode: tiles carry their cells as data, a tile of
    h rows is h * 56 + (h - 1) * 8 px high, and no tile body takes a tap (the designer's overlay does)."""
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    sizes = page.evaluate(
        """() => {
          const holder = document.createElement('div');
          holder.id = 'design-holder';
          document.body.prepend(holder);
          const bundle = JSON.parse(document.getElementById('judge-bundle').textContent);
          delete bundle.run;
          const view = RCJJudge.Renderer.create(holder, { bundle, mode: 'design', device: 'land' });
          view.setPage('scoring');
          view.setZoom('full');
          return [...holder.querySelectorAll('.rj-tile')].map((n) => [
            n.dataset.ref, Number(n.dataset.h), n.getBoundingClientRect().height,
            getComputedStyle(n.firstElementChild).pointerEvents,
          ]);
        }"""
    )
    assert {ref for ref, *_ in sizes} >= {"f:sc_map", "f:sc_clock", "f:sc_runctl", "g:sc_stretch"}
    for ref, rows, height, pointer in sizes:
        assert height == rows * 56 + (rows - 1) * 8, ref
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


def test_on_a_phone_the_run_controls_bar_covers_nothing_at_the_end_of_the_scoring_page(
    page, judged
):
    judged.started(FRESH)
    page.set_viewport_size({"width": 390, "height": 600})
    open_page(page, judged, "scoring")
    page.wait_for_timeout(300)
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    page.wait_for_timeout(200)
    boxes = page.evaluate(
        """() => {
          const grid = document.querySelector('.rj-grid');
          const bar = grid.querySelector('.rj-t-sc_runctl').getBoundingClientRect();
          const others = [...grid.children].filter((n) => !n.classList.contains('rj-t-sc_runctl') && n.offsetHeight);
          const last = others.reduce((a, n) => (n.getBoundingClientRect().bottom > a.getBoundingClientRect().bottom ? n : a));
          return { bar: [bar.top, bar.bottom], last: last.getBoundingClientRect().bottom, ref: last.dataset.ref };
        }"""
    )
    assert boxes["last"] <= boxes["bar"][0] + 0.5, f"the bar covers {boxes['ref']}: {boxes}"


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
    ("width", "device"),
    [(1280, "land"), (940, "land"), (939, "port"), (600, "port"), (599, "phone")],
)
def test_the_device_is_picked_from_the_width_of_the_host(page, judged, width, device):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    holder = crafted(page, width=width)
    assert holder.evaluate("h => h.querySelector('.rj-grid').dataset.device") == device


def test_a_device_with_no_arrangement_stacks_the_landscape_tiles(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    holder = crafted(page, "delete l.scoring.phone; delete l.scoring.port;", width=500)
    tiles = holder.evaluate(
        """h => [h.querySelector('.rj-grid').dataset.stacked,
          ...[...h.querySelectorAll('.rj-grid > .rj-tile')].map((n) => [n.dataset.x, n.dataset.w])]"""
    )
    assert tiles[0] == "1"
    assert all(t == ["0", "12"] for t in tiles[1:])


def test_a_last_round_group_is_drawn_only_on_the_last_stretch(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    drawn = page.evaluate(
        """() => {
          const bundle = JSON.parse(document.getElementById('judge-bundle').textContent);
          const g = bundle.screen.groups.find((x) => x.show === 'last_round');
          if (!g) return null;
          const rounds = RCJJudge.Model.rounds(bundle);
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
          const g = bundle.screen.groups.find((x) => x.show !== 'last_round' && x.members.length);
          l.land = l.land.filter((t) => t.ref !== `g:${g.id}`);
          l.phone = [...(l.phone || []), { ref: `g:${g.id}`, x: 0, y: 40, w: 12, h: 2 }];
          const holder = document.createElement('div');
          holder.style.width = '1280px';
          document.body.prepend(holder);
          const view = RCJJudge.Renderer.create(holder, { bundle, mode: 'judge', state: { start: { checks: {} }, signatures: {}, ui: {} } });
          view.setPage('review');
          return [g.label, [...holder.querySelectorAll('.rj-grp h3 span')].map((n) => n.textContent)];
        }"""
    )
    assert titles[0] in titles[1]


@pytest.mark.parametrize("width", [1280, 390])
def test_the_judge_sees_no_empty_rows_where_a_tile_is_hidden_or_a_row_is_unused(
    page, judged, width
):
    """On the first stretch the last-stretch group is hidden; a hole in the stored arrangement too."""
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    rows = page.evaluate(
        """(width) => {
          const bundle = JSON.parse(document.getElementById('judge-bundle').textContent);
          const l = bundle.screen.layouts.scoring;
          for (const d of ['land', 'port', 'phone']) {
            if (l[d]) l[d].forEach((t) => { if (t.y > 0) t.y += 3; });
          }
          const holder = document.createElement('div');
          holder.style.width = width + 'px';
          document.body.prepend(holder);
          const first = RCJJudge.Model.rounds(bundle)[0];
          const view = RCJJudge.Renderer.create(holder, { bundle, mode: 'judge', state: { start: { checks: {} }, round: first.id } });
          view.setPage('scoring');
          const covered = new Set();
          holder.querySelectorAll('.rj-grid > .rj-tile').forEach((n) => {
            for (let r = Number(n.dataset.y); r < Number(n.dataset.y) + Number(n.dataset.h); r++) covered.add(r);
          });
          const top = Math.max(...covered);
          return [top + 1, covered.size];
        }""",
        width,
    )
    assert rows[0] == rows[1], f"rows used {rows[0]}, rows covered {rows[1]}: a row is empty"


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


def test_a_tile_keeps_the_width_the_organizer_gave_it_on_a_phone_unless_its_neighbour_is_hidden(
    page, judged
):
    """A deliberately narrow lone tile stays narrow; a tile beside a last-stretch group (hidden on the
    first stretch) takes the full width once it is alone in its rows."""
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    widths = page.evaluate(
        """() => {
          const bundle = JSON.parse(document.getElementById('judge-bundle').textContent);
          const g = bundle.screen.groups.find((x) => x.show === 'last_round');
          const arr = bundle.screen.layouts.scoring.phone;
          const at = (ref) => arr.find((t) => t.ref === ref);
          const clock = at('f:sc_clock'), runctl = at('f:sc_runctl'), last = at(`g:${g.id}`);
          // the clock is narrow and alone in its rows; the last-stretch group stands beside the run controls' row
          clock.x = 0; clock.w = 6;
          runctl.w = 6; runctl.x = 0; runctl.h = 1;
          last.x = 6; last.w = 6; last.y = runctl.y; last.h = 1;
          const first = RCJJudge.Model.rounds(bundle)[0];
          const out = {};
          for (const mode of ['judge', 'try']) {
            const holder = document.createElement('div');
            holder.style.width = '390px';
            document.body.prepend(holder);
            const view = RCJJudge.Renderer.create(holder, { bundle, mode, device: 'phone', state: { start: { checks: {} }, round: first.id } });
            view.setPage('scoring');
            const w = (ref) => { const n = holder.querySelector(`[data-ref="${ref}"]`); return n && Number(n.dataset.w); };
            out[mode] = [w('f:sc_clock'), w('f:sc_runctl')];
          }
          return out;
        }"""
    )
    assert widths["judge"][0] == 6, "the organizer's narrow lone tile keeps its width"
    assert widths["judge"][1] == 12, "the tile beside the hidden group fills the row"
    assert widths["try"] == widths["judge"], "Try it is the judge's page"
