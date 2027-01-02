"""The judge screen designer's JavaScript: the tabs, and the Screen tab's grid editor (placing, moving,
resizing and removing tiles by pointer and keyboard, copying the tablet arrangement, Save and reload).
What Save writes and refuses is tested beside the views (rescue/tests/test_judge_designer.py)."""

import re

import pytest
from django.conf import settings
from django.test import Client
from django.urls import reverse
from playwright.sync_api import expect

from core.models import Tournament
from rescue.judge.models import RescueJudgeScreenTemplate
from rescue.rules import library
from tests.browser.designer_pages import (
    CLOCK,
    MAP,
    arrangement,
    box_of,
    drag,
    fresh,
    grab,
    limits,
    problems,
    scale,
    settled,
    stages,
    tile,
)
from tests.browser.judge_pages import laid_out, open_designer

pytestmark = pytest.mark.usefixtures("loop_screens")

# The tile a test grabs: a locked one that always exists on the Scoring page.


@pytest.fixture
def designer(db, context, live_server, page):
    return open_designer(context, live_server, page)


def flow_height(page, ref):
    """The height in px (on screen) of the blocks of a group tile: lower when the tile is wider, as they wrap less."""
    return page.evaluate(
        """(ref) => document.querySelector(`#jd-preview .rj-tile[data-ref="${ref}"] .rj-flow`).getBoundingClientRect().height""",
        ref,
    )


def first_group(page):
    return page.locator("#jd-pal .jd-pchip.grp").first.get_attribute("data-pal")


def _the_tab_in_the_address_stays_on_a_reload(designer):
    page = designer
    page.get_by_role("tab", name="Blocks").click()
    expect(page.get_by_role("tab", name="Blocks")).to_have_attribute("aria-selected", "true")
    assert page.url.endswith("#blocks")
    page.reload()
    expect(page.get_by_role("tab", name="Blocks")).to_have_attribute("aria-selected", "true")
    expect(page.locator("#jd-panel-screen")).to_be_hidden()
    page.get_by_role("tab", name="Screen").click()
    expect(page.locator("#jd-preview .jd-ot").first).to_be_visible()


def _a_dragged_chip_places_a_group_where_it_is_dropped_undo_takes_it_back_and_enter_places_it_in_the_first_free_spot(
    designer,
):
    page = designer
    ref = first_group(page)
    free = arrangement(page)[ref]
    tile(page, ref).focus()
    page.keyboard.press("Delete")
    expect(tile(page, ref)).to_have_count(0)
    chip = page.locator(f'#jd-pal [data-pal="{ref}"]')
    expect(chip).not_to_have_class(re.compile("is-placed"))

    grid, k = box_of(page.locator("#jd-preview .rj-grid")), scale(page)
    box = box_of(chip)
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.mouse.move(grid["x"] + (free[0] + 1) * k, grid["y"] + (free[1] + 1) * k, steps=8)
    page.mouse.up()

    expect(tile(page, ref)).to_have_count(1)
    expect(chip).to_have_class(re.compile("is-placed"))
    assert [
        abs(a - b) <= 8 and a % 8 == 0
        for a, b in zip(arrangement(page)[ref][:2], free[:2], strict=True)
    ] == [True, True]  # dropped at the pointer, snapped to 8
    assert problems(page) == []
    expect(page.locator("#jd-undo")).to_have_attribute("title", re.compile("Place"))
    page.locator("#jd-undo").click()
    expect(tile(page, ref)).to_have_count(0)

    chip.focus()  # by keyboard: the first free spot
    page.keyboard.press("Enter")
    expect(tile(page, ref)).to_have_count(1)
    assert problems(page) == []


def _a_move_onto_another_tile_is_refused_and_nothing_changes(designer):
    page = designer
    before = arrangement(page)
    (cx, cy, *_), (mx, my, *_) = before[CLOCK], before[MAP]
    drag(page, tile(page, CLOCK), mx - cx, my - cy)
    assert arrangement(page) == before
    expect(page.locator("#jd-say")).to_contain_text("taken")
    expect(page.locator("#jd-undo")).to_be_disabled()
    expect(page.locator("#jd-save")).to_be_disabled()


def _a_resize_snaps_to_the_limits_of_the_tile_and_never_overlaps(designer):
    page = designer
    handle = tile(page, CLOCK).locator("[data-rh]")
    lim = limits(page, CLOCK)
    drag(page, handle, -2000, -2000)  # far below the smallest size
    settled(page, CLOCK, w=lim["min"][0], h=lim["min"][1])
    drag(page, handle, 2000, 2000)  # far above the largest, and into the tiles around it
    w, h = arrangement(page)[CLOCK][2:]
    assert w <= lim["max"][0] and h <= lim["max"][1]
    assert problems(page) == []


def _shift_arrows_resize_a_tile_and_delete_removes_a_group_but_never_a_locked_tile(designer):
    page = designer
    before = arrangement(page)[MAP]
    tile(page, MAP).focus()
    page.keyboard.press("Shift+ArrowLeft")
    settled(page, MAP, w=before[2] - 8)
    expect(page.locator("#jd-undo")).to_have_attribute("title", re.compile("Resize"))

    page.keyboard.press("Delete")
    expect(tile(page, MAP)).to_have_count(1)
    expect(page.locator("#jd-say")).to_contain_text("locked")
    page.keyboard.press("ArrowRight")  # into the room the resize left: one step of 8 px
    settled(page, MAP, x=before[0] + 8)
    assert problems(page) == []

    ref = first_group(page)
    tile(page, ref).focus()
    page.keyboard.press("Delete")
    expect(tile(page, ref)).to_have_count(0)
    expect(page.locator("#jd-undo")).to_have_attribute("title", re.compile("Remove"))


def shrink_map(page, steps=5):
    """Makes room beside the map tile (8 px a step); returns its rectangle after."""
    before = arrangement(page)[MAP]
    assert before[2] - limits(page, MAP)["min"][0] >= 8 * steps, (
        "the map tile has no room to shrink"
    )
    tile(page, MAP).focus()
    for _ in range(steps):
        page.keyboard.press("Shift+ArrowLeft")
    settled(page, MAP, w=before[2] - 8 * steps)
    return arrangement(page)[MAP]


def _a_drag_snaps_to_8_px_and_alt_places_it_exactly(designer):
    page = designer
    x = shrink_map(designer)[0]
    drag(page, tile(page, MAP), 13, 0)  # 13 px is no multiple of 8
    settled(page, MAP, x=x + 16)
    assert all(v % 8 == 0 for v in arrangement(page)[MAP][:2])
    drag(page, tile(page, MAP), 21, 0, alt=True)  # Alt: no snap
    expect(page.locator(f'#jd-preview .rj-tile[data-ref="{MAP}"]')).not_to_have_attribute(
        "data-x", str(x + 16)
    )
    assert abs(arrangement(page)[MAP][0] - (x + 37)) <= 1
    drag(page, tile(page, MAP).locator("[data-rh]"), -13, 0)  # a resize snaps as well
    assert arrangement(page)[MAP][2] % 8 == 0
    assert problems(page) == []


def _an_edge_near_another_tiles_edge_shows_a_guide_and_snaps_to_it(designer):
    page = designer
    found = page.evaluate(
        """() => { const D = window.RCJDesigner, S = D.App.state(), L = D.Layouts, grid = S.data.bundle.tiles.grid;
          const arr = L.arrangement(S.doc, 'scoring', 'land'), box = L.area(grid, 'scoring', 'land');
          for (const t of arr) {
            if (t.ref === L.STRIP) continue;
            const lim = L.limits(S.doc, S.data.bundle.tiles, t.ref), e = L.edges(arr, [t.ref, L.STRIP], box);
            const x = e.x.find(v => v > t.x + lim.min[0] + 4 && v < t.x + t.w - 4);
            if (x !== undefined) return {ref: t.ref, axis: 'x', edge: x, end: t.x + t.w};
            const y = e.y.find(v => v > t.y + lim.min[1] + 4 && v < t.y + t.h - 4);
            if (y !== undefined) return {ref: t.ref, axis: 'y', edge: y, end: t.y + t.h};
          }
          return null; }"""
    )
    assert found, "no tile has another tile's edge inside it"
    k = scale(page)
    px, py = grab(page, tile(page, found["ref"]).locator("[data-rh]"))
    d = (found["edge"] + 3 - found["end"]) * k  # 3 px past the edge
    page.mouse.move(
        px + (d if found["axis"] == "x" else 0), py + (d if found["axis"] == "y" else 0), steps=6
    )
    expect(page.locator("#jd-preview .jd-g" + found["axis"])).to_have_count(1)
    page.mouse.up()
    expect(page.locator("#jd-preview .jd-g" + found["axis"])).to_have_count(0)
    key = "w" if found["axis"] == "x" else "h"
    start = "x" if found["axis"] == "x" else "y"
    arr = arrangement(page)[found["ref"]]
    assert arr["xywh".index(start)] + arr["xywh".index(key)] == found["edge"]
    assert problems(page) == []


GROUP = "g:sc_stretch"


def _a_group_can_be_shorter_when_it_is_wider_and_narrowing_it_raises_its_height(designer):
    page = designer
    x, _, _, _ = arrangement(page)[GROUP]
    widest = 1016 - x  # the room right of the tile
    wide_min, narrow_min = limits(page, GROUP, widest)["min"][1], limits(page, GROUP, 248)["min"][1]
    assert wide_min < narrow_min  # its blocks sit side by side when it is wide
    tile(page, GROUP).click()
    page.locator('#jd-insp [data-f="w"]').fill(str(widest))
    page.locator('#jd-insp [data-f="w"]').press("Tab")
    settled(page, GROUP, w=widest)
    page.locator('#jd-insp [data-f="h"]').fill(str(wide_min))
    page.locator('#jd-insp [data-f="h"]').press("Tab")
    settled(page, GROUP, h=wide_min)  # accepted at this width
    page.locator('#jd-insp [data-f="w"]').fill("248")
    page.locator('#jd-insp [data-f="w"]').press("Tab")
    settled(page, GROUP, w=248, h=narrow_min)  # narrower: taller, as the blocks need
    assert problems(page) == []


def _a_group_reflows_its_blocks_while_it_is_resized_before_the_mouse_is_released(designer):
    page = designer
    _, _, w, _ = arrangement(page)[GROUP]
    k = scale(page)
    px, py = grab(page, tile(page, GROUP).locator("[data-rh]"))
    page.mouse.move(px - (w - 248) * k, py, steps=6)  # narrow, not released
    narrow = flow_height(page, GROUP)
    page.mouse.move(px + 8 * k, py, steps=6)  # wide
    wide = flow_height(page, GROUP)
    page.mouse.up()
    assert wide < narrow  # the blocks wrapped less in the wider tile, before the release
    assert problems(page) == []


def _the_inspector_sets_the_size_and_place_in_px(designer):
    page = designer
    x, _, w, _ = shrink_map(designer)
    tile(page, MAP).click()
    page.locator('#jd-insp [data-f="w"]').fill(str(w - 13))  # any integer, not only multiples of 8
    page.locator('#jd-insp [data-f="w"]').press("Tab")
    settled(page, MAP, w=w - 13)
    page.locator('#jd-insp [data-f="x"]').fill(str(x + 3))
    page.locator('#jd-insp [data-f="x"]').press("Tab")
    settled(page, MAP, x=x + 3, w=w - 13)
    assert problems(page) == []


# The map drawing against its tile: what sticks out, how far it is off centre, its shape, and the free room left
MAP_DRAWN = """(root) => {
  const tile = document.querySelector(`${root} .rj-tile[data-ref="f:sc_map"]`);
  const t = tile.getBoundingClientRect();
  const map = tile.querySelector('.rj-map');
  const m = map.getBoundingClientRect();
  const box = tile.querySelector('.rj-mapwrap').getBoundingClientRect();
  const [w, h] = map.style.aspectRatio.split('/').map(Number);
  const k = m.width / map.offsetWidth;
  return {
    out: Math.max(t.left - m.left, t.top - m.top, m.right - t.right, m.bottom - t.bottom),
    off: Math.max(Math.abs((m.left - box.left) - (box.right - m.right)), Math.abs((m.top - box.top) - (box.bottom - m.bottom))),
    shape: Math.abs(m.width / m.height / (w / h) - 1),
    room: Math.min(box.width - m.width, box.height - m.height) / k,
  };
}"""


def _the_map_tile_takes_any_shape_and_the_map_keeps_its_proportions_centred_in_it(designer, to):
    page = designer
    # no block tiles, and the other locked tiles in the corner neither shape reaches: room both ways
    page.evaluate(
        """() => {
          const at = (ref, x, y, w, h) => ({ ref: "f:" + ref, x, y, w, h });
          RCJDesigner.App.state().doc.layouts.scoring.land = [at("sc_map", 0, 0, 640, 424),
            at("sc_clock", 680, 300, 336, 80), at("sc_stretches", 680, 388, 336, 112), at("sc_runctl", 680, 508, 336, 120)];
        }"""
    )
    page.locator('#jd-preview .jd-ot[data-ref="f:sc_map"]').focus()
    page.keyboard.press("Shift+ArrowLeft")  # the change redraws the preview
    expect(page.locator('#jd-preview .rj-tile[data-ref^="g:"]')).to_have_count(0)
    handle = tile(page, MAP).locator("[data-rh]")
    *_, w, h = arrangement(page)[MAP]
    drag(page, handle, to[0] - w, to[1] - h)
    settled(page, MAP, w=to[0], h=to[1])

    def check(root):
        laid_out(page)
        found = page.evaluate(MAP_DRAWN, root)
        assert found["out"] <= 0.5 and found["off"] <= 2 and found["shape"] < 0.01, found
        assert found["room"] <= 20, found  # as large as fits: it meets the frame in one direction

    check("#jd-preview")
    page.get_by_role("button", name="Try it").click()
    check(".jd-try")


def _copying_the_tablet_landscape_arrangement_gives_a_valid_phone_arrangement(designer):
    page = designer
    page.get_by_role("button", name="Phone").click()
    page.get_by_role("button", name="Copy from tablet landscape").click()
    expect(page.locator('#jd-preview .rj-grid[data-device="phone"]')).to_be_visible()
    placed = arrangement(page)
    assert {CLOCK, MAP, "f:sc_runctl"} <= set(placed)
    assert problems(page) == []
    width = page.evaluate("() => RCJDesigner.App.state().data.bundle.tiles.grid.width.phone")
    assert all(w >= 1 and x + w <= width for x, y, w, h in placed.values())
    page.locator("#jd-undo").click()
    expect(page.locator("#jd-undo")).to_be_disabled()


def _fit_shows_a_tablet_whole_but_a_phone_fits_by_width_and_scrolls(designer):
    page = designer
    measure = """() => {
        const room = document.querySelector('#jd-preview'), box = room.querySelector('.rj-stage'), dev = box.querySelector('.rj-dev');
        return {z: Number(dev.style.getPropertyValue('--z')), room: room.clientWidth, whole: dev.getBoundingClientRect().bottom <= box.getBoundingClientRect().bottom + 1,
                scrolls: box.scrollHeight > box.clientHeight + 1};
    }"""
    tablet = page.evaluate(measure)
    assert tablet["whole"] and not tablet["scrolls"]  # the whole frame, width and height
    page.get_by_role("button", name="Phone").click()
    expect(page.locator('#jd-preview .rj-grid[data-device="phone"]')).to_be_visible()
    phone = page.evaluate(measure)
    assert phone["z"] == pytest.approx(min(1, (phone["room"] - 8) / 438), abs=0.01)  # width only
    assert phone["scrolls"] and not phone["whole"]  # the box scrolls, no taller than the window


def _a_change_in_the_scrolled_phone_preview_keeps_where_it_was_scrolled(designer):
    page = designer
    page.get_by_role("button", name="Phone").click()
    page.get_by_role("button", name="Copy from tablet landscape").click()
    # The card is drawn again (a new element) at each change and again when the server answers, so a
    # locator's element can be a detached one that reads 0: ask the page for the card on show each time.
    scroll = "() => document.querySelector('#jd-preview .rj-stage').scrollTop"
    page.evaluate(
        "() => { const e = document.querySelector('#jd-preview .rj-stage'); e.scrollTop = e.scrollHeight; }"
    )
    placed = arrangement(page)
    lowest = max(placed, key=lambda ref: placed[ref][1] + placed[ref][3])
    tile(page, lowest).focus()
    before_scroll = page.evaluate(scroll)  # after the focus: it may scroll the tile into view
    assert before_scroll > 0
    for key in (
        "ArrowDown",
        "ArrowUp",
        "ArrowLeft",
        "ArrowRight",
        "Shift+ArrowUp",
        "Shift+ArrowLeft",
    ):
        tile(page, lowest).focus()  # a preview answer may have redrawn the overlay
        page.keyboard.press(key)  # the first one the arrangement allows
        for _ in range(20):  # the move is committed on the next frame
            if arrangement(page)[lowest] != placed[lowest]:
                break
            page.evaluate("() => new Promise((done) => requestAnimationFrame(done))")
        if arrangement(page)[lowest] != placed[lowest]:
            break
    assert arrangement(page)[lowest] != placed[lowest]  # the frame was drawn again
    assert page.evaluate(scroll) == before_scroll


def _the_designer_keeps_the_pages_default_width_and_fit_shows_the_frame_whole_in_the_room_left(
    designer, width
):
    page = designer
    page.set_viewport_size({"width": width, "height": 1000})
    page.get_by_role("button", name="Fit", exact=True).click()
    expect(page.locator("#jd-preview .jd-ot").first).to_be_visible()
    got = page.evaluate(
        """async () => {
        await new Promise(requestAnimationFrame);
        const r = (s) => document.querySelector(s).getBoundingClientRect();
        const pg = r('.page'), room = r('#jd-preview'), card = r('#jd-preview .rj-stage'), dev = r('#jd-preview .rj-dev');
        return {page: pg.width, roomRight: room.right, cardRight: card.right, whole: dev.right <= card.right + 1 && dev.bottom <= card.bottom + 1};
    }"""
    )
    assert got["page"] <= 1280  # the default container: its cap, not the window
    assert got["cardRight"] <= got["roomRight"] + 1
    assert got["whole"]


def _the_preview_card_is_as_big_as_its_frame_and_the_inspector_is_left_of_it(
    designer, device, zoom
):
    """No empty area: the card is the frame plus its padding at Fit and at 100%, next to the inspector."""
    page = designer
    page.get_by_role("button", name=device, exact=True).click()
    page.get_by_role("button", name=zoom, exact=True).click()
    expect(page.locator("#jd-preview .jd-ot").first).to_be_visible()
    box = page.evaluate(
        """() => {
        const card = document.querySelector('#jd-preview .rj-stage'), dev = card.querySelector('.rj-dev');
        const c = card.getBoundingClientRect(), d = dev.getBoundingClientRect(), i = document.querySelector('.jd-insp').getBoundingClientRect();
        const n = document.querySelector('#jd-cards').getBoundingClientRect();
        return {pad: parseFloat(getComputedStyle(card).paddingLeft), left: d.left - c.left, top: d.top - c.top,
                right: c.right - d.right, bottom: c.bottom - d.bottom, gap: c.left - i.right,
                cardsBelow: n.top >= i.bottom && n.left === i.left};
    }"""
    )
    for side in ("left", "top", "right", "bottom"):
        assert box[side] == pytest.approx(box["pad"], abs=1.5), side
    assert 0 <= box["gap"] < 24  # directly right of the inspector
    assert box["cardsBelow"]  # the Checks card sits in the same column under the inspector


def _try_it_opens_the_page_full_screen_closes_with_escape_and_a_tap_works(designer):
    page = designer
    page.get_by_role("button", name="Try it").click()
    overlay = page.get_by_role("dialog")
    expect(overlay).to_be_visible()
    box = overlay.bounding_box()
    assert (box["x"], box["y"], box["width"], box["height"]) == (0, 0, *page.viewport_size.values())
    for ref in (MAP, CLOCK, "f:sc_runctl"):
        expect(overlay.locator(f'.rj-tile[data-ref="{ref}"]')).to_have_count(1)
    expect(overlay.get_by_role("button", name="Close")).to_be_focused()
    # nothing of the designer can be reached: its tabs are inert
    assert page.evaluate(
        "() => document.querySelector('#jd-tab-blocks').closest('[inert]') !== null"
    )
    page.keyboard.press("Tab")
    assert page.evaluate("() => !!document.activeElement.closest('.jd-try')")

    more = overlay.get_by_role("button", name=re.compile("One more: Lack of progress"))
    more.click()  # the real judge page: a tap changes its own sample state
    expect(overlay.get_by_label(re.compile("Lack of progress: 1"))).to_be_visible()
    expect(page.locator("#jd-undo")).to_be_disabled()  # nothing of the draft changed

    page.keyboard.press("Escape")
    expect(overlay).to_have_count(0)
    expect(page.get_by_role("button", name="Try it")).to_be_focused()
    expect(page.locator("#jd-preview .jd-ot").first).to_be_visible()

    # Review's signing cards are under the fold of Try it's window, as in the edit view
    page.get_by_role("button", name="Review and sign").click()
    cards = ["1. Judge signature", "2. Captain"]
    for name in cards:
        expect(page.locator("#jd-preview").get_by_role("heading", name=name)).to_be_visible()
    page.get_by_role("button", name="Try it").click()
    for name in cards:
        expect(overlay.get_by_role("heading", name=name)).not_to_be_in_viewport()
    overlay.get_by_role("button", name="Next: sign →").click()
    for name in cards:
        expect(overlay.get_by_role("heading", name=name)).to_be_in_viewport()
    page.keyboard.press("Escape")
    page.get_by_role("button", name="Scoring", exact=True).click()


def _the_try_it_frame_keeps_its_size_when_a_group_appears_and_the_tiles_keep_their_cells(
    designer,
):
    """Try it's frame is a window of one size (the device's designed width), scaled once to the screen: answering
    Checkpoint reached shows the evacuation group inside it and nothing around it moves or resizes."""
    page = designer
    page.get_by_role("button", name="Scoring").click()
    page.evaluate(
        """() => { const rounds = RCJDesigner.App.api.data().bundle.map.rounds;
                  rounds.forEach((r, i) => { r.zone = i === rounds.length - 1; }); }"""
    )  # the evacuation zone is in the last stretch
    preview = page.evaluate(
        "() => { const d = document.querySelector('#jd-preview .rj-dev'); return [d.offsetWidth, d.offsetHeight]; }"
    )
    page.get_by_role("button", name="Try it").click()
    overlay = page.get_by_role("dialog")
    expect(overlay.locator(".rj-dev")).to_be_visible()
    measure = """() => {
        const d = document.querySelector('.jd-try .rj-dev');
        return {
          size: [d.offsetWidth, d.offsetHeight],
          scale: d.style.transform,
          stage: document.querySelector('.jd-try .rj-stage').style.height,
          rows: Object.fromEntries([...document.querySelectorAll('.jd-try .rj-tile')].map(t => [t.dataset.ref, t.dataset.y])),
        };
    }"""
    before = page.evaluate(measure)
    assert before["size"][0] == preview[0]  # as wide as the designer's preview frame
    assert "g:sc_last" not in before["rows"]

    overlay.locator('[data-op="yes"]').first.click()  # Checkpoint reached: the zone group shows
    expect(overlay.locator('.rj-tile[data-ref="g:sc_last"]')).to_have_count(1)
    after = page.evaluate(measure)
    assert after["size"] == before["size"] and after["scale"] == before["scale"]
    assert after["stage"] == before["stage"]
    assert {k: v for k, v in after["rows"].items() if k != "g:sc_last"} == before["rows"]


def _the_map_picker_redraws_the_preview_and_try_it_on_another_map_inside_the_same_frame(
    db, context, live_server, page
):
    page = open_designer(context, live_server, page, second_map=True)
    picker = page.locator(
        "#jd-map"
    )  # the app's pick list, one choice: every map of the stage, by name
    first_name = picker.locator("[data-pl-row] label").first.inner_text()  # drawn first
    expect(picker.locator("[data-pl-row] label")).to_have_text([first_name, "Short"])
    pick = page.get_by_role("button", name=re.compile("^Map:"))
    expect(pick).to_have_text(f"Map: {first_name}")
    page.get_by_role("button", name="Scoring").click()

    def dots(root):
        return root.locator(".rj-rounds .rj-dot").count()

    frame = "() => { const d = document.querySelector('.jd-try .rj-dev'); return [d.offsetWidth, d.offsetHeight, d.style.transform]; }"
    assert dots(page.locator("#jd-preview")) == 3
    # the map is drawn as the map editor draws it, not as an empty grid
    expect(page.locator("#jd-preview svg.rj-img .med-tile").first).to_be_attached()
    page.get_by_role("button", name="Try it").click()
    overlay = page.get_by_role("dialog")
    first = page.evaluate(frame)
    assert dots(overlay) == 3
    # the edit view draws the map as Try it does: the same picture, and the same elements in the same places (its
    # taps are off), with no sample tiles and the same frame round the stretch
    snapshot = """root => ({
        tiles: Object.fromEntries([...root.querySelectorAll('.rj-maptile')].map(e => [e.dataset.id || '?', e.getAttribute('style')])),
        frame: [...root.querySelectorAll('.rj-frame-tile')].map(e => e.getAttribute('style')),
        picture: (root.querySelector('svg.rj-img') || {}).innerHTML,
    })"""
    in_preview = page.locator("#jd-preview .rj-mapwrap").evaluate(snapshot)
    in_try_it = overlay.locator(".rj-mapwrap").evaluate(snapshot)
    assert in_preview["tiles"] and "?" not in in_preview["tiles"]
    assert in_preview == in_try_it
    assert page.locator("#jd-preview .rj-maptile[disabled]").count() == len(in_preview["tiles"])

    overlay.get_by_role(
        "button", name=re.compile("^Map:")
    ).click()  # the pick list of the overlay's header
    overlay.get_by_label("Short").check()
    expect(overlay.locator(".rj-rounds .rj-dot")).to_have_count(2)
    # the picture follows the map, not only the buttons over it
    assert overlay.locator("svg.rj-img").inner_html() != in_try_it["picture"]
    assert page.evaluate(frame) == first  # the frame does not move or resize
    page.keyboard.press("Escape")
    expect(pick).to_have_text("Map: Short")  # the toolbar's pick list follows the overlay's
    expect(page.locator("#jd-preview .rj-rounds .rj-dot")).to_have_count(2)  # the preview follows

    pick.click()  # and the toolbar's own pick redraws too
    picker.get_by_label(first_name).check()
    expect(page.locator("#jd-preview .rj-rounds .rj-dot")).to_have_count(3)
    pick.click()
    picker.get_by_label("Short").check()
    expect(page.locator("#jd-preview .rj-rounds .rj-dot")).to_have_count(2)

    page.reload()  # the choice is kept for this stage in this browser
    expect(pick).to_have_text("Map: Short")
    expect(page.locator("#jd-preview .rj-tile").first).to_be_visible()
    page.get_by_role("button", name="Scoring").click()
    expect(page.locator("#jd-preview .rj-rounds .rj-dot")).to_have_count(2)

    page.get_by_role("button", name="Review and sign").click()
    page.get_by_role("button", name="Try it").click()
    short_rows = overlay.locator(".rj-t-rv_list .rj-item").count()
    overlay.get_by_role("button", name=re.compile("^Map:")).click()
    overlay.get_by_label(first_name).check()
    expect(overlay.locator(".rj-t-rv_list .rj-item")).not_to_have_count(
        short_rows
    )  # more stretches, more rows


def _the_toolbar_is_one_row_from_the_left_with_icon_buttons(designer):
    page = designer
    undo = page.locator("#jd-undo")
    assert undo.inner_text().strip() == "↶"  # no visible text naming the step
    expect(undo).to_have_attribute("aria-label", "Undo")
    expect(page.locator("#jd-redo")).to_have_attribute("aria-label", "Redo")
    pick_buttons = page.locator(".jd-topbar [data-pl-pop-btn]")
    parts = [
        undo,
        page.locator("#jd-redo"),
        pick_buttons.nth(0),
        pick_buttons.nth(1),
        page.locator("#jd-save"),
    ]
    boxes = [box_of(part) for part in parts]
    bar = box_of(page.locator("#jd-topbar"))
    assert max(b["y"] for b in boxes) - min(b["y"] for b in boxes) < 12  # one row
    assert [b["x"] for b in boxes] == sorted(
        b["x"] for b in boxes
    )  # Undo, Redo, Map, Template, Save
    assert (
        boxes[-1]["x"] + boxes[-1]["width"] < bar["x"] + bar["width"] * 0.7
    )  # no right-aligned group


def _choosing_the_empty_screen_in_the_template_list_asks_then_replaces_the_screen_and_undo_takes_it_back(
    designer,
):
    page = designer
    template = page.get_by_role("button", name=re.compile("^Template: Rescue Line"))
    blocks = "() => RCJDesigner.App.api.doc().blocks.length"
    before = page.evaluate(blocks)
    assert before > 0

    template.click()
    page.locator("#jd-template").get_by_label("Empty judge screen").check()
    dialog = page.locator("dialog[open]")
    expect(dialog).to_contain_text("flows")  # what changes: blocks, groups, arrangement, flows
    dialog.locator("[data-rcj=action]").click()

    expect(page.locator("#jd-undo")).to_have_attribute("title", re.compile("empty screen"))
    expect(
        page.get_by_role("button", name=re.compile("^Template: Empty judge screen"))
    ).to_be_visible()
    assert page.evaluate(blocks) < before
    expect(page.locator("#jd-save")).to_be_enabled()
    page.locator("#jd-undo").click()
    assert page.evaluate(blocks) == before
    expect(template).to_have_text(re.compile("Rescue Line"))
    expect(page.locator("#jd-save")).to_be_disabled()  # back to what is saved


def _a_new_template_is_added_to_the_list_from_the_screen_on_show(designer):
    page = designer
    page.get_by_role("button", name=re.compile("^Template:")).click()
    page.locator("#jd-template").get_by_label("Save this screen as a new template…").check()
    dialog = page.locator("dialog[open]")
    dialog.get_by_label("Template name").fill("Our screen")
    dialog.locator("[data-rcj=action]").click()
    expect(page.locator("#jd-say")).to_contain_text("Our screen")
    expect(page.locator("#jd-template").get_by_label("Our screen")).to_have_count(1)
    expect(page.get_by_role("button", name=re.compile("^Template: Rescue Line"))).to_be_visible()
    assert RescueJudgeScreenTemplate.objects.filter(
        name="Our screen", tournament__isnull=False
    ).exists()


def time_input(id, limit=None, default=False):
    return {"id": id, "label": id.title(), "limit": limit, "default": default}


CLOCK_CHOICES = [
    (
        [time_input("t1", 300, True)],
        "",
        "t1",
        ["T1 · 5:00"],
    ),  # one node: that option, no "default"
    (
        [time_input("t1", None), time_input("t2", 120, True), time_input("t3", 60)],
        "",
        "t2",  # no link: the node the clock fills shows chosen
        ["T1 · no limit", "T2 · 2:00", "T3 · 1:00"],
    ),
    ([time_input("t1", 300, True), time_input("t2", 120)], "t2", "t2", None),  # linked
    (
        [time_input("t1"), time_input("t2")],
        "",
        "",  # none has a limit: Not linked shows, not the first node
        ["Not linked: no Time input has a limit", "T1 · no limit", "T2 · no limit"],
    ),
    ([], "", None, None),  # no Time input: no choice
]


def _the_clock_tile_shows_the_time_input_the_clock_fills(page):
    for inputs, current, shown, options in CLOCK_CHOICES:
        _clock_choice(page, inputs, current, shown, options)


def _clock_choice(page, inputs, current, shown, options):
    found = page.evaluate(
        """([inputs, current]) => {
          const box = document.createElement("div");
          box.innerHTML = RCJDesigner.Inspector.html({
            name: "Run clock", why: "", locked: true, kind: "f", item: null, template: "", tile: { x: 0, y: 0, w: 8, h: 8 },
            lim: { min: [8, 8], max: [16, 16] }, area: { w: 16, h: 16 }, pageName: "Scoring", deviceName: "Tablet",
            error: "", library: false, clock: { inputs, current },
          });
          const select = box.querySelector("#jd-clock");
          return { value: select && select.value, options: select && [...select.options].map((o) => o.textContent), text: box.textContent };
        }""",
        [inputs, current],
    )
    assert found["value"] == shown
    if options:
        assert found["options"] == options
    if not inputs:
        assert "The rules have no Time input, so the clock has no limit." in found["text"]
    else:
        assert len(found["options"]) == len(inputs) + (shown == "")


def _a_saved_arrangement_is_the_one_a_reload_shows(designer):
    page = designer
    tile(page, MAP).focus()
    page.keyboard.press("Shift+ArrowLeft")
    arranged = arrangement(page)
    page.locator("#jd-save").click()
    expect(page.locator("#jd-status")).to_contain_text("Saved")
    page.reload()
    expect(page.locator("#jd-preview .jd-ot").first).to_be_visible()
    assert arrangement(page) == arranged


def _a_save_after_a_lost_connection_tries_again(designer):
    page = designer
    page.route("**/*", lambda r: r.abort() if r.request.method == "POST" else r.continue_())
    tile(page, MAP).focus()
    page.keyboard.press("Shift+ArrowLeft")
    expect(page.locator("#jd-cards")).to_contain_text("Could not reach the server")
    # a Must fix listed before the connection was lost does not hold the Save back either
    page.evaluate("RCJDesigner.App.state().data.checks = [{level: 'must', text: 'Old', sel: ''}]")
    page.unroute("**/*")
    page.locator("#jd-save").click()
    expect(page.locator("#jd-status")).to_contain_text("Saved")
    page.console_errors.clear()  # the lost connection's


def _a_change_made_while_a_save_is_out_stays_unsaved(designer):
    page = designer
    tile(page, MAP).focus()
    page.keyboard.press("Shift+ArrowLeft")
    page.evaluate(
        """() => { const f = window.fetch; window.fetch = (u, o) => /"save"/.test(o.body)
        ? (window.__saveOut = true, new Promise(r => setTimeout(r, 600)).then(() => f(u, o))) : f(u, o); }"""
    )
    page.locator("#jd-save").click()
    expect(page.locator("#jd-save")).to_be_disabled()  # one Save at a time
    page.wait_for_function("window.__saveOut === true")  # the Save request is out
    tile(page, MAP).focus()
    page.keyboard.press("Shift+ArrowLeft")
    expect(page.locator("#jd-status")).to_contain_text("Unsaved changes")
    expect(page.locator("#jd-notice")).to_be_hidden()
    expect(page.locator("#jd-save")).to_be_enabled()


def _a_card_the_organizer_closed_stays_closed_and_one_with_no_work_starts_closed(designer):
    page = designer
    checks = page.locator("details[data-card=checks]")
    expect(checks).not_to_have_attribute("open", "")  # nothing to fix: closed
    page.locator("details[data-card=checks] > summary").click()
    expect(checks).to_have_attribute("open", "")
    tile(page, MAP).click()  # a redraw keeps what the organizer chose
    expect(checks).to_have_attribute("open", "")
    page.locator("details[data-card=checks] > summary").click()  # the organizer closes it again
    expect(checks).not_to_have_attribute("open", "")
    tile(page, MAP).click()  # a redraw of the cards
    expect(checks).not_to_have_attribute("open", "")


@pytest.fixture
def library_designer(db, context, live_server, page, admin_user):
    """A site admin in the designer on the bundled Rescue Line template (library mode)."""
    library.load_bundled_templates()
    row = RescueJudgeScreenTemplate.objects.get(name="Rescue Line 2027")
    client = Client()
    client.force_login(admin_user)
    cookie = client.cookies[settings.SESSION_COOKIE_NAME].value
    context.add_cookies(
        [{"name": settings.SESSION_COOKIE_NAME, "value": cookie, "url": live_server.url}]
    )
    page.goto(live_server.url + reverse("rescue_judge_templates:library_edit", args=[row.pk]))
    expect(page.locator("#jd-preview .jd-ot").first).to_be_visible()
    page.row = row
    return page


def _a_template_opens_in_the_designer_and_keeps_a_moved_tile_and_a_new_name(library_designer):
    page = library_designer
    row = page.row
    expect(page.locator("#jd-save")).to_have_text("Save template")
    expect(page.locator("#jd-facts").get_by_label("Name")).to_have_value("Rescue Line 2027")

    tile(page, MAP).focus()
    page.keyboard.press("Shift+ArrowLeft")
    arranged = arrangement(page)
    page.locator("#jd-facts").get_by_label("Name").fill("Rescue Line, tidied")
    expect(page.locator("#jd-status")).to_contain_text("Unsaved changes")
    page.locator("#jd-save").click()
    expect(page.locator("#jd-status")).to_contain_text("Saved")

    page.reload()
    expect(page.locator("#jd-preview .jd-ot").first).to_be_visible()
    expect(page.locator("#jd-facts").get_by_label("Name")).to_have_value("Rescue Line, tidied")
    assert arrangement(page) == arranged
    row.refresh_from_db()
    assert row.name == "Rescue Line, tidied"

    # a template links nothing, so nothing talks about links; its flows edit, score actions only show
    page.get_by_role("tab", name="Blocks").click()
    for word in ("Not linked", "To do", "Linked to", "Rules:", "Start again"):
        for area in ("#jd-panel-blocks", "#jd-cards", ".jd-topbar", "[data-jd] .meta-row"):
            expect(page.locator(area).get_by_text(word, exact=False)).to_have_count(0)
    page.get_by_role("tab", name="Flow").click()
    expect(page.locator(".rg-palette .rg-chip", has_text="Advance")).to_be_enabled()
    expect(page.locator(".rg-palette .rg-chip", has_text="Set to N")).to_be_disabled()
    expect(page.get_by_text("belong to the rule set", exact=False).first).to_be_visible()


def _an_archived_tournament_says_it_is_read_only_and_offers_no_editing(page):
    tournament = Tournament.objects.get()
    tournament.is_archived = True
    tournament.save()
    fresh(page)
    expect(page.locator("#jd-status")).to_have_text("Archived: read only")
    expect(page.locator("#jd-save")).to_be_hidden()


def _a_templates_score_actions_and_what_feeds_them_cannot_be_changed(library_designer):
    page = library_designer
    page.get_by_role("tab", name="Flow").click()
    panel = page.locator("#jd-panel-flow")
    panel.get_by_role("button", name=re.compile("Group · Stretch")).click()
    nodes = panel.locator(".rg-node")
    total = page.evaluate("() => RCJDesigner.App.api.doc().flows.sc_stretch.links.length")
    panel.get_by_role("button", name=re.compile("Link from .* to Raise")).click(force=True)
    panel.get_by_role("button", name="Remove this link").click()
    assert (
        page.evaluate("() => RCJDesigner.App.api.doc().flows.sc_stretch.links.length") == total
    )  # a link into the rule set's nodes cannot be deleted
    expect(panel.get_by_role("button", name=re.compile("Link from .* to Raise"))).to_have_count(1)
    dialog = page.locator("#rg-dialog")
    for text in ("Raise", "Checkpoint reached"):  # the score action and the answer that decides it
        nodes.filter(has_text=text).first.locator(".rg-node-head").dblclick()
        expect(dialog).to_contain_text("belong to the rule set")
        expect(dialog.get_by_role("button", name="Remove node")).to_have_count(0)
        dialog.get_by_role("button", name="Apply").click()
        expect(dialog.locator(".rg-js-alert")).to_contain_text("belong to the rule set")
        dialog.get_by_role("button", name="Cancel").click()
    nodes.filter(has_text="Advance to next stretch").first.locator(".rg-node-head").dblclick()
    expect(dialog.get_by_role("button", name="Remove node")).to_have_count(
        1
    )  # a screen action stays yours


def _a_selected_review_tile_does_not_pull_the_designer_back_to_the_review_page(designer):
    designer.get_by_role("button", name="Review and sign").click()
    tile(designer, "f:rv_list").click()
    expect(designer.locator("#jd-inspector, .jd-insp").first).to_contain_text("What was scored")

    designer.get_by_role("button", name="Start", exact=True).click()
    expect(designer.locator('#jd-preview .rj-tile[data-ref="f:st_clock"]')).to_be_visible()


def _a_group_a_flow_switches_in_is_dropped_onto_its_place_and_try_it_shows_one_of_them(
    designer,
):
    page = designer
    page.evaluate(
        """() => RCJDesigner.App.api.commit("add a group", () => {
          const doc = RCJDesigner.App.api.doc();
          doc.blocks.push({ id: "pt", kind: "text", label: "Penalty stretch", enter: "text", link: null, origin: "stage" });
          doc.groups.push({ id: "alt", label: "Penalty", members: ["pt"], origin: "stage" });
          doc.flows.alt = { nodes: [], links: [] };
        })"""
    )
    page.locator('#jd-pal [data-pal="g:alt"]').focus()
    page.keyboard.press("Enter")  # its own tile, before any flow switches to it
    expect(tile(page, "g:alt")).to_have_count(1)
    page.evaluate(
        """() => RCJDesigner.App.api.commit("switch on No", () => {
          const flow = RCJDesigner.App.api.doc().flows.sc_stretch;
          flow.nodes.push({ id: "sw", type: "act", x: 0, y: 0, do: "switch", tgt: "g:alt", scope: "run" });
          flow.links.push({ from: "n3", to: "sw" });
        })"""
    )
    before = arrangement(page)
    grab(page, tile(page, "g:alt"))
    host = box_of(tile(page, "g:sc_stretch"))
    page.mouse.move(host["x"] + host["width"] / 2, host["y"] + host["height"] / 2, steps=8)
    page.mouse.up()

    expect(tile(page, "g:alt")).to_have_count(0)
    del before["g:alt"]
    assert arrangement(page) == before  # nothing else moved
    tabs = tile(page, "g:sc_stretch").get_by_role("group", name="Groups that share this place")
    expect(tabs.get_by_role("button", name="Penalty")).to_have_attribute("aria-pressed", "true")
    slot = page.locator('#jd-preview .rj-tile[data-ref="g:sc_stretch"]')
    expect(slot).to_contain_text("Penalty stretch")
    tabs.get_by_role("button", name="Stretch").press("Enter")
    expect(slot).to_contain_text("Checkpoint reached")
    expect(slot).not_to_contain_text("Penalty stretch")
    page.keyboard.press("Escape")
    tabs.get_by_role("button", name="Penalty").click()  # by pointer, with nothing selected
    expect(slot).to_contain_text("Penalty stretch")
    expect(slot.locator(".rj-switched")).to_have_count(
        0
    )  # the judge's banner stays out of the edit view

    page.get_by_role("button", name="Try it").click()
    overlay = page.get_by_role("dialog")
    expect(overlay.get_by_text("Checkpoint reached")).to_be_visible()
    expect(overlay.get_by_text("Penalty stretch")).to_have_count(0)
    overlay.get_by_role("button", name="No, not reached").click()
    expect(overlay.get_by_text("Penalty stretch")).to_be_visible()
    expect(overlay.get_by_role("button", name="No, not reached")).to_have_count(0)


def _the_team_check_tiles_of_the_start_page_move_on_their_own_and_a_photo_can_go_and_come_back(
    designer,
):
    page = designer
    page.get_by_role("button", name="Start", exact=True).click()
    refs = ("f:st_name", "f:st_inspection", "f:st_team_photo", "f:st_robot_photo")
    for ref in refs:
        expect(tile(page, ref)).to_have_count(1)
    for ref in ("f:st_name", "f:st_inspection"):
        expect(tile(page, ref).locator("[data-rm]")).to_have_count(0)
    for ref in ("f:st_robot_photo", "f:st_team_photo"):
        tile(page, ref).focus()
        page.keyboard.press("Delete")
        expect(tile(page, ref)).to_have_count(0)
        page.locator(f'#jd-pal [data-pal="{ref}"]').click()
        expect(tile(page, ref)).to_have_count(1)
    # each moves by itself: clear one, then move the next into the room it leaves
    tile(page, "f:st_team_photo").focus()
    page.keyboard.press("Delete")
    before = arrangement(page)
    y = before["f:st_robot_photo"][1]
    x = before["f:st_robot_photo"][0]
    tile(page, "f:st_robot_photo").focus()
    page.keyboard.press("ArrowLeft")
    settled(page, "f:st_robot_photo", x=x - 8, y=y)
    after = arrangement(page)
    assert {r: v for r, v in after.items() if r != "f:st_robot_photo"} == {
        r: v for r, v in before.items() if r != "f:st_robot_photo"
    }
    assert problems(page) == []


def test_the_screen_tab_places_moves_resizes_and_removes_tiles(designer):
    """One designer world for every editing gesture: the page loads are cheaper than a world per gesture."""

    def map_shapes(page):
        for i, to in enumerate([(960, 280), (336, 640), (640, 96)]):
            if i:
                fresh(page)
            _the_map_tile_takes_any_shape_and_the_map_keeps_its_proportions_centred_in_it(page, to)

    stages(
        designer,
        _a_dragged_chip_places_a_group_where_it_is_dropped_undo_takes_it_back_and_enter_places_it_in_the_first_free_spot,
        _a_move_onto_another_tile_is_refused_and_nothing_changes,
        _a_resize_snaps_to_the_limits_of_the_tile_and_never_overlaps,
        _shift_arrows_resize_a_tile_and_delete_removes_a_group_but_never_a_locked_tile,
        _a_drag_snaps_to_8_px_and_alt_places_it_exactly,
        _an_edge_near_another_tiles_edge_shows_a_guide_and_snaps_to_it,
        _a_group_can_be_shorter_when_it_is_wider_and_narrowing_it_raises_its_height,
        _a_group_reflows_its_blocks_while_it_is_resized_before_the_mouse_is_released,
        _the_inspector_sets_the_size_and_place_in_px,
        _the_team_check_tiles_of_the_start_page_move_on_their_own_and_a_photo_can_go_and_come_back,
        map_shapes,
    )


def test_the_preview_the_toolbar_and_try_it_fit_their_room_and_keep_their_place(designer):
    """One designer world for the layout rules of the preview, the toolbar and Try it."""

    def card_sizes(page):
        for device, zoom in [
            ("Tablet landscape", "Fit"),
            ("Tablet portrait", "Fit"),
            ("Phone", "100%"),
        ]:
            _the_preview_card_is_as_big_as_its_frame_and_the_inspector_is_left_of_it(
                page, device, zoom
            )

    def widths(page):
        for width in (1280, 1920):
            _the_designer_keeps_the_pages_default_width_and_fit_shows_the_frame_whole_in_the_room_left(
                page, width
            )

    stages(
        designer,
        _the_tab_in_the_address_stays_on_a_reload,
        _copying_the_tablet_landscape_arrangement_gives_a_valid_phone_arrangement,
        _fit_shows_a_tablet_whole_but_a_phone_fits_by_width_and_scrolls,
        _a_change_in_the_scrolled_phone_preview_keeps_where_it_was_scrolled,
        card_sizes,
        _the_toolbar_is_one_row_from_the_left_with_icon_buttons,
        _a_selected_review_tile_does_not_pull_the_designer_back_to_the_review_page,
        _a_card_the_organizer_closed_stays_closed_and_one_with_no_work_starts_closed,
        _the_clock_tile_shows_the_time_input_the_clock_fills,
        _try_it_opens_the_page_full_screen_closes_with_escape_and_a_tap_works,
        _the_try_it_frame_keeps_its_size_when_a_group_appears_and_the_tiles_keep_their_cells,
        _a_group_a_flow_switches_in_is_dropped_onto_its_place_and_try_it_shows_one_of_them,
        widths,  # last: it resizes the window
    )


def test_templates_save_and_an_archived_tournament(designer):
    """One designer world for what writes, ending with the tournament archived (read-only)."""
    stages(
        designer,
        _choosing_the_empty_screen_in_the_template_list_asks_then_replaces_the_screen_and_undo_takes_it_back,
        _a_change_made_while_a_save_is_out_stays_unsaved,
        _a_save_after_a_lost_connection_tries_again,
        _a_saved_arrangement_is_the_one_a_reload_shows,
        _a_new_template_is_added_to_the_list_from_the_screen_on_show,
        _an_archived_tournament_says_it_is_read_only_and_offers_no_editing,
    )


def test_a_library_template_opens_in_the_designer_with_its_score_actions_locked(library_designer):
    _a_templates_score_actions_and_what_feeds_them_cannot_be_changed(library_designer)
    fresh(library_designer)
    _a_template_opens_in_the_designer_and_keeps_a_moved_tile_and_a_new_name(library_designer)


def test_the_map_picker_redraws_the_preview_and_try_it_inside_the_same_frame(
    db, context, live_server, page
):
    _the_map_picker_redraws_the_preview_and_try_it_on_another_map_inside_the_same_frame(
        db, context, live_server, page
    )
