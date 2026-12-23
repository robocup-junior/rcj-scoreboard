"""A tablet's judge page is one window (D146): every tile keeps its share of the tile area in both directions, and a
tile whose content needs more room shows it smaller. Nothing overlaps, scrolls or is cut off. A phone's tiles are
stacked and the page scrolls."""

import re

import pytest
from django.template.loader import render_to_string
from playwright.sync_api import expect

from tests.browser.judge_pages import (
    FRESH,
    laid_out,
    open_designer,
    open_page,
    settled,
    with_flows,
)

SIZES = [
    {"width": 1024, "height": 768},
    {"width": 1180, "height": 820},
    {"width": 1280, "height": 800},
    {"width": 820, "height": 1180},
    {"width": 1024, "height": 600},  # short: the content of its tiles is shown smaller
]
# the size whose controls keep their touch size; a smaller tablet shows a full tile's content smaller
ROOMY = {"width": 1280, "height": 800}

FRAME_CHECK = """(root) => {
  const rect = (n) => n.getBoundingClientRect();
  const grid = document.querySelector(`${root} .rj-grid`);
  const tiles = [...grid.querySelectorAll(':scope > .rj-tile')];
  const label = (n) => n.dataset.ref;
  const overlaps = [];
  tiles.forEach((a, i) => tiles.slice(i + 1).forEach((b) => {
    const p = rect(a), q = rect(b);
    if (p.left < q.right - 0.5 && q.left < p.right - 0.5 && p.top < q.bottom - 0.5 && q.top < p.bottom - 0.5) overlaps.push([label(a), label(b)]);
  }));
  // everything a tile shows is inside the tile, and the tile has nothing to scroll (an open list is not part of it)
  const clipped = tiles.filter((n) => {
    const body = n.firstElementChild, box = rect(n);
    const out = [...body.querySelectorAll('*')].filter((c) => !c.closest('.rj-tilepop, .sr-only, .visually-hidden')).some((c) => {
      const r = rect(c);
      return r.width && r.height && (r.left < box.left - 1 || r.top < box.top - 1 || r.right > box.right + 1 || r.bottom > box.bottom + 1);
    });
    return out || body.scrollHeight > body.clientHeight + 1 || body.scrollWidth > body.clientWidth + 1;
  }).map(label);
  const scrollers = tiles.flatMap((n) => [n, ...n.querySelectorAll('*')])
    .filter((n) => /auto|scroll/.test(getComputedStyle(n).overflowX + getComputedStyle(n).overflowY))
    .filter((n) => n.scrollHeight > n.clientHeight + 1 || n.scrollWidth > n.clientWidth + 1)
    .map((n) => String(n.className));
  // the designed arrangement: tiles of one left edge keep it, and a tile designed under or beside another stays so
  const byX = {};
  tiles.forEach((n) => (byX[n.dataset.x] = byX[n.dataset.x] || []).push(rect(n).left));
  const columns = Object.values(byX).filter((lefts) => lefts.length > 1);
  const misaligned = columns.filter((lefts) => Math.max(...lefts) - Math.min(...lefts) > 0.5);
  const reordered = [];
  tiles.forEach((a) => tiles.forEach((b) => {
    if (+a.dataset.y + +a.dataset.h <= +b.dataset.y && rect(a).bottom > rect(b).top + 0.5) reordered.push([label(a), label(b)]);
    if (+a.dataset.x + +a.dataset.w <= +b.dataset.x && rect(a).right > rect(b).left + 0.5) reordered.push([label(a), label(b)]);
  }));
  const small = [...document.querySelectorAll(`${root} button, ${root} a.rj-btn`)]
    .filter((n) => n.offsetParent !== null)
    .map((n) => {
      const r = rect(n);
      const icon = n.matches('.rj-sq, .rj-icon, .rj-dot, .rj-x');
      const floor = n.matches('.rj-x') ? 36 : n.matches('.rj-secondary, .rj-link') ? 40 : 44;
      return [(n.getAttribute('aria-label') || n.textContent).trim().slice(0, 30), r.width, r.height, floor, icon];
    })
    .filter(([, w, h, floor, icon]) => h < floor - 0.5 || (icon && w < floor - 0.5) || (!icon && w < 24));
  // the clock tile is never narrower than its play button
  const clock = tiles.find((n) => n.dataset.ref === 'f:sc_clock');
  const play = clock && clock.querySelector('.rj-icon');
  const playCut = play && rect(play).right > rect(clock).right + 0.5 ? [rect(play).right, rect(clock).right] : null;
  // a map's buttons never lie over each other
  const cells = [...grid.querySelectorAll('.rj-maptile')].map(rect);
  const stacked = cells.filter((p, i) => cells.slice(i + 1).some((q) => p.left < q.right - 0.5 && q.left < p.right - 0.5 && p.top < q.bottom - 0.5 && q.top < p.bottom - 0.5)).length;
  const shrunk = tiles.filter((n) => n.firstElementChild.style.transform).map(label);
  const doc = document.documentElement;
  return { tiles: tiles.length, columns: columns.length, overlaps, clipped, scrollers, misaligned, reordered, small, playCut, shrunk, stacked,
    sideways: doc.scrollWidth - doc.clientWidth, down: doc.scrollHeight - doc.clientHeight, bottom: rect(grid).bottom - innerHeight };
}"""


def check_frame(found):
    assert found["overlaps"] == [], found
    assert found["clipped"] == [], found
    assert found["scrollers"] == [], found
    assert found["misaligned"] == [] and found["reordered"] == [], found
    assert not found["playCut"], found
    assert found["sideways"] <= 0, found
    assert found["stacked"] == 0, found


@pytest.mark.parametrize("size", SIZES, ids=lambda s: f"{s['width']}x{s['height']}")
@pytest.mark.parametrize("name", ["start", "scoring", "review"])
def test_a_tablets_tiles_keep_their_place_and_hold_their_content_in_one_window(
    page, judged, size, name
):
    judged.started(FRESH)
    page.set_viewport_size(size)
    open_page(page, judged, name)
    if name == "review":
        settled(page)
    laid_out(page)
    found = page.evaluate(FRAME_CHECK, "#judge-app")
    assert found["tiles"] >= 2, found
    if name == "scoring":
        assert found["columns"] >= 1, found  # there is an alignment to keep
    check_frame(found)
    assert found["bottom"] <= 0.5, found  # the tiles end inside the window
    if name != "review":  # Review's signing is under its fold
        assert found["down"] <= 0, found
    if size == ROOMY:
        assert found["small"] == [], found


def test_a_judge_page_leaves_out_the_bar_of_changes_that_wait_to_be_published(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    laid_out(page)
    bar = render_to_string("tournament/_publish_bar.html", {"bar": {"parts": ["1 change"]}})
    page.evaluate(
        "bar => document.querySelector('.main').insertAdjacentHTML('afterbegin', bar)", bar
    )
    expect(page.locator("[data-publish-bar]")).to_be_hidden()


def narrow_run_controls(bundle):
    """The run controls (Scoring, tablet landscape) are made narrow, so their rows wrap and they need more height."""
    tile = next(
        t for t in bundle["screen"]["layouts"]["scoring"]["land"] if t["ref"] == "f:sc_runctl"
    )
    tile["w"] = 160


def test_a_tile_that_needs_more_room_shows_its_content_smaller_and_nothing_moves(page, judged):
    judged.started(FRESH)
    page.set_viewport_size(SIZES[-1])
    with_flows(page, narrow_run_controls)
    open_page(page, judged, "scoring")
    laid_out(page)
    found = page.evaluate(FRAME_CHECK, "#judge-app")
    assert "f:sc_runctl" in found["shrunk"], found
    check_frame(found)
    # every tile is where the arrangement says, as a share of the tile area
    off = page.evaluate(
        """() => {
          const grid = document.querySelector('#judge-app .rj-grid');
          const g = grid.getBoundingClientRect();
          return [...grid.children].map((n) => {
            const r = n.getBoundingClientRect();
            return Math.max(Math.abs((r.top - g.top) / g.height - n.dataset.y / 760), Math.abs(r.height / g.height - n.dataset.h / 760),
              Math.abs((r.left - g.left) / g.width - n.dataset.x / 1016), Math.abs(r.width / g.width - n.dataset.w / 1016));
          });
        }"""
    )
    assert max(off) < 0.002, off


def test_a_phone_in_portrait_keeps_the_clocks_play_button_and_every_tiles_content(page, judged):
    judged.started(FRESH)
    page.set_viewport_size({"width": 390, "height": 844})
    open_page(page, judged, "scoring")
    laid_out(page)
    found = page.evaluate(FRAME_CHECK, "#judge-app")
    assert not found["playCut"], found
    assert found["overlaps"] == [] and found["clipped"] == [], found
    assert found["sideways"] <= 0, found
    assert found["shrunk"] == [] and found["down"] > 0, (
        found
    )  # a phone's tiles grow and the page scrolls


def test_try_it_shows_the_page_in_a_picked_tablet_size_that_turns_is_kept_and_never_scrolls(
    db, context, live_server, page
):
    page = open_designer(context, live_server, page)
    page.get_by_role("button", name="Try it").click()
    overlay = page.get_by_role("dialog")
    frame = overlay.locator(".rj-viewport")
    expect(frame).to_have_css("width", "1048px")  # the device being designed
    laid_out(page)
    check_frame(page.evaluate(FRAME_CHECK, ".jd-try"))

    map_tile = overlay.locator('.rj-tile[data-ref="f:sc_map"]')
    designed = map_tile.evaluate("t => t.offsetWidth")

    overlay.locator(".jd-try-size [data-pl-pop-btn]").click()
    overlay.get_by_label(re.compile("iPad Air")).check()
    expect(frame).to_have_css("width", "1180px")
    # the tiles are laid out again at that width (proportional to it), not a 1048 px frame scaled
    wider = map_tile.evaluate("t => t.offsetWidth")
    assert wider > designed * 1.08, (designed, wider)
    expect(frame).to_have_css("height", "820px")
    laid_out(page)
    check_frame(page.evaluate(FRAME_CHECK, ".jd-try"))

    overlay.get_by_role("button", name="Rotate").click()
    expect(frame).to_have_css("width", "820px")
    expect(frame).to_have_css("height", "1180px")
    expect(overlay.locator(".rj-grid")).to_have_attribute("data-device", "port")

    page.keyboard.press("Escape")
    page.reload()  # the choice is kept in this browser
    page.get_by_role("button", name="Try it").click()
    frame = page.get_by_role("dialog").locator(".rj-viewport")
    expect(frame).to_have_css("width", "820px")
    expect(frame).to_have_css("height", "1180px")


@pytest.mark.parametrize(
    ("ref", "width"), [("f:sc_clock", 336), ("f:sc_stretches", 336), ("f:sc_map", 672)]
)
def test_a_fixed_tile_is_measured_by_its_real_content_and_the_map_leaves_no_empty_strip(
    page, judged, ref, width
):
    """Renderer.measureGroup gives the height the real content needs at a width (the clock with its ▶, the stretch
    numbers, the map in its aspect); a tile of that height holds it exactly, a tile 8 px lower cuts it off (the map is fitted into it instead)."""
    judged.started(FRESH)
    open_page(page, judged, "scoring")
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


OFFENDERS = """() => {
  const view = document.querySelector('.jd-try');
  const dev = view.querySelector('.rj-dev').getBoundingClientRect();
  const frame = view.querySelector('.rj-viewport');
  const phone = !!frame.querySelector('.rj-grid[data-device="phone"]');
  // nothing in Try it scrolls, but the frame of a phone, which scrolls as the phone would
  const cuts = [view, ...view.querySelectorAll('*')]
    .filter((n) => !(phone && n === frame))
    .filter((n) => !n.closest('.rj-tile-body'))
    .filter((n) => (n.clientHeight > 0 && n.scrollHeight > n.clientHeight + 1) || (n.clientWidth > 0 && n.scrollWidth > n.clientWidth + 1))
    .map((n) => n.tagName.toLowerCase() + '.' + String(n.className).slice(0, 30));
  return { cuts, inside: [dev.left, dev.top, dev.right, dev.bottom].map(Math.round), room: [innerWidth, innerHeight] };
}"""


@pytest.mark.parametrize(
    "window",
    [{"width": 1280, "height": 800}, {"width": 1024, "height": 768}],
    ids=["1280x800", "1024x768"],
)
@pytest.mark.parametrize("size", ["Galaxy Tab A", "Phone"])
def test_try_it_scales_the_whole_frame_to_fit_the_screen_so_nothing_in_it_scrolls(
    db, context, live_server, page, window, size
):
    page.set_viewport_size(window)
    page = open_designer(context, live_server, page)
    page.get_by_role("button", name="Try it").click()
    overlay = page.get_by_role("dialog")
    overlay.locator(".jd-try-size [data-pl-pop-btn]").click()
    overlay.get_by_label(re.compile(size)).check()
    laid_out(page)
    found = page.evaluate(OFFENDERS)
    assert found["cuts"] == [], found
    left, top, right, bottom = found["inside"]
    assert left >= 0 and top >= 0 and right <= window["width"] and bottom <= window["height"], found

    page.set_viewport_size({"width": 900, "height": 600})  # the frame is fitted again
    laid_out(page)
    found = page.evaluate(OFFENDERS)
    assert found["cuts"] == [] and found["inside"][2] <= 900 and found["inside"][3] <= 600, found
