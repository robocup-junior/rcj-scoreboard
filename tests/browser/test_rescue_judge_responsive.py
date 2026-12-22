"""The judge's Start, Scoring and Review pages are drawn as proportions of the window (D144): the tiles keep their
arrangement, what is inside a tile is normal CSS at its normal size, and a tile that needs more room grows and
pushes the tiles under it down. Nothing overlaps, nothing is clipped, every control keeps its touch size."""

import re

import pytest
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
]

FRAME_CHECK = """() => {
  const rect = (n) => n.getBoundingClientRect();
  const tiles = [...document.querySelectorAll('#judge-app .rj-grid > .rj-tile')];
  const label = (n) => n.dataset.ref;
  const overlaps = [];
  tiles.forEach((a, i) => tiles.slice(i + 1).forEach((b) => {
    const p = rect(a), q = rect(b);
    if (p.left < q.right - 0.5 && q.left < p.right - 0.5 && p.top < q.bottom - 0.5 && q.top < p.bottom - 0.5) overlaps.push([label(a), label(b)]);
  }));
  // a tile's body holds its whole content: nothing is cut off, at the side or at the bottom
  const clipped = tiles.filter((n) => {
    const body = n.firstElementChild;
    return body.scrollHeight > body.clientHeight + 1 || body.scrollWidth > body.clientWidth + 1;
  }).map(label);
  const byX = {};
  tiles.forEach((n) => (byX[n.dataset.x] = byX[n.dataset.x] || []).push(rect(n).left));
  const columns = Object.values(byX).filter((lefts) => lefts.length > 1);
  const misaligned = columns.filter((lefts) => Math.max(...lefts) - Math.min(...lefts) > 0.5);
  const small = [...document.querySelectorAll('#judge-app button, #judge-app a.rj-btn')]
    .filter((n) => n.offsetParent !== null)
    .map((n) => {
      const r = rect(n);
      const icon = n.matches('.rj-sq, .rj-icon, .rj-dot, .rj-x');
      const floor = n.matches('.rj-x') ? 36 : n.matches('.rj-secondary, .rj-link') ? 40 : 44;
      return [(n.getAttribute('aria-label') || n.textContent).trim().slice(0, 30), r.width, r.height, floor, icon];
    })
    .filter(([, w, h, floor, icon]) => h < floor - 0.5 || (icon && w < floor - 0.5) || (!icon && w < 24));
  // the clock tile is never narrower than its play button: the button's right edge is inside the tile's inner padding (4 px)
  const clock = tiles.find((n) => n.dataset.ref === 'f:sc_clock');
  const play = clock && clock.querySelector('.rj-icon');
  const playCut = play && rect(play).right > rect(clock).right - 4 + 0.5 ? [rect(play).right, rect(clock).right] : null;
  const doc = document.documentElement;
  return { tiles: tiles.length, columns: columns.length, overlaps, clipped, misaligned, small, playCut, sideways: doc.scrollWidth - doc.clientWidth };
}"""


@pytest.mark.parametrize("size", SIZES, ids=lambda s: f"{s['width']}x{s['height']}")
@pytest.mark.parametrize("name", ["start", "scoring", "review"])
def test_the_tiles_keep_their_arrangement_and_their_content_at_every_tablet_size(
    page, judged, size, name
):
    judged.started(FRESH)
    page.set_viewport_size(size)
    open_page(page, judged, name)
    if name == "review":
        settled(page)
    laid_out(page)
    found = page.evaluate(FRAME_CHECK)
    assert found["tiles"] >= 2, found
    if name == "scoring":
        assert found["columns"] >= 1, found  # there is an alignment to keep
    assert found["overlaps"] == [], found
    assert found["clipped"] == [], found
    assert found["misaligned"] == [], found
    assert found["small"] == [], found
    assert not found["playCut"], found
    assert found["sideways"] <= 0, found


def test_a_phone_in_portrait_keeps_the_clocks_play_button_and_every_tiles_content(page, judged):
    judged.started(FRESH)
    page.set_viewport_size({"width": 390, "height": 844})
    open_page(page, judged, "scoring")
    laid_out(page)
    found = page.evaluate(FRAME_CHECK)
    assert not found["playCut"], found
    assert found["overlaps"] == [] and found["clipped"] == [], found
    assert found["sideways"] <= 0, found


def narrow_run_controls(bundle):
    """The run controls (Scoring, tablet landscape) are made narrow, so their rows wrap and they need more height."""
    tile = next(
        t for t in bundle["screen"]["layouts"]["scoring"]["land"] if t["ref"] == "f:sc_runctl"
    )
    tile["w"] = 220


def test_a_tile_that_needs_more_height_grows_and_the_tiles_under_it_move_down(page, judged):
    judged.started(FRESH)
    page.set_viewport_size(SIZES[2])
    open_page(page, judged, "scoring")
    laid_out(page)
    ref = "f:sc_runctl"

    def geometry(locator_page):
        return locator_page.evaluate(
            """(ref) => {
              const tiles = [...document.querySelectorAll('#judge-app .rj-grid > .rj-tile')].map((n) => ({ n, r: n.getBoundingClientRect(), d: n.dataset }));
              const me = tiles.find((t) => t.d.ref === ref);
              // the tiles below it that share a column with it, in the designed arrangement
              const below = tiles.filter((t) => t !== me && +t.d.y >= +me.d.y + +me.d.h && +t.d.x < +me.d.x + +me.d.w && +me.d.x < +t.d.x + +t.d.w);
              return { height: me.r.height, designed: +me.d.h, bottom: me.r.bottom, belowTops: below.map((t) => t.r.top) };
            }""",
            ref,
        )

    before = geometry(page)
    page.unroute_all()
    with_flows(page, narrow_run_controls)
    open_page(page, judged, "scoring")
    laid_out(page)
    after = geometry(page)
    assert after["height"] > before["height"] + 8, (before, after)  # it grew to hold its content
    assert after["belowTops"], after  # the arrangement has tiles under it
    assert all(top >= after["bottom"] - 0.5 for top in after["belowTops"]), after
    expect(page.locator("#judge-app .rj-grid")).to_be_visible()


NO_SCROLLBARS = """() => {
  const frame = document.querySelector('.jd-try .rj-viewport');
  const scrolls = (n) => /auto|scroll/.test(getComputedStyle(n).overflowY + getComputedStyle(n).overflowX);
  const tiles = [...frame.querySelectorAll('.rj-grid > .rj-tile')].map((t) => t.firstElementChild);
  return {
    fits: !RCJJudge.Renderer.frameOverflow(frame.closest('.jd-try-host')),
    flagged: frame.hasAttribute('data-overflow'),
    scrollers: [frame, ...tiles].filter(scrolls).length,
    tilesHold: tiles.every((b) => b.scrollHeight <= b.clientHeight + 1),
  };
}"""


def test_try_it_shows_the_page_in_a_picked_tablet_size_that_turns_is_kept_and_never_scrolls(
    db, context, live_server, page
):
    page = open_designer(context, live_server, page)
    page.get_by_role("button", name="Try it").click()
    overlay = page.get_by_role("dialog")
    frame = overlay.locator(".rj-viewport")
    expect(frame).to_have_css("width", "1048px")  # the device being designed
    found = page.evaluate(NO_SCROLLBARS)
    assert found == {"fits": True, "flagged": False, "scrollers": 0, "tilesHold": True}

    map_tile = overlay.locator('.rj-tile[data-ref="f:sc_map"]')
    designed = map_tile.evaluate("t => t.offsetWidth")

    overlay.locator(".jd-try-size [data-pl-pop-btn]").click()
    overlay.get_by_label(re.compile("iPad Air")).check()
    expect(frame).to_have_css("width", "1180px")
    # the tiles are laid out again at that width (proportional to it), not a 1048 px frame scaled
    wider = map_tile.evaluate("t => t.offsetWidth")
    assert wider > designed * 1.08, (designed, wider)
    expect(frame).to_have_css("height", "820px")
    found = page.evaluate(NO_SCROLLBARS)
    assert found["scrollers"] == 0 and found["tilesHold"]
    assert (
        found["fits"] is not found["flagged"]
    )  # what does not fit is cut off and the frame says so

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
  const dev = document.querySelector('.jd-try .rj-dev').getBoundingClientRect();
  const frame = view.querySelector('.rj-viewport');
  // the frame itself holds a page taller than its window when the screen does not fit it: cut off, and it says so
  const cut = frame.scrollHeight > frame.clientHeight + 1 || frame.scrollWidth > frame.clientWidth + 1;
  const cuts = [view, ...view.querySelectorAll('*')]
    .filter((n) => n !== frame)
    .filter((n) => (n.clientHeight > 0 && n.scrollHeight > n.clientHeight) || (n.clientWidth > 0 && n.scrollWidth > n.clientWidth))
    .map((n) => n.tagName.toLowerCase() + '.' + String(n.className).slice(0, 30));
  return { cuts, cut, flagged: frame.hasAttribute('data-overflow'), inside: [dev.left, dev.top, dev.right, dev.bottom].map(Math.round), room: [innerWidth, innerHeight] };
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
    assert found["cut"] == found["flagged"], found
    left, top, right, bottom = found["inside"]
    assert left >= 0 and top >= 0 and right <= window["width"] and bottom <= window["height"], found

    page.set_viewport_size({"width": 900, "height": 600})  # the frame is fitted again
    laid_out(page)
    found = page.evaluate(OFFENDERS)
    assert found["cuts"] == [] and found["inside"][2] <= 900 and found["inside"][3] <= 600, found
