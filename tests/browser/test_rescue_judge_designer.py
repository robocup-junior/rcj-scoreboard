"""The judge screen designer's JavaScript: the tabs, and the Screen tab's grid editor (placing, moving,
resizing and removing tiles by pointer and keyboard, copying the tablet arrangement, Save and reload).
What Save writes and refuses is tested beside the views (rescue/tests/test_judge_designer.py)."""

import re

import pytest
from django.conf import settings
from django.test import Client
from django.urls import reverse
from playwright.sync_api import expect

from core.models import TournamentMembership
from rescue.judge.models import RescueJudgeScreenTemplate
from rescue.rules import library
from rescue.tests.factories import RescueMapFactory
from rescue.tests.line_map_helpers import line_doc
from rescue.tests.rules_helpers import stage_url
from rescue.tests.views_helpers import _map_with_two_checkpoints, _member, _run_stage

# The tile a test grabs: a locked one that always exists on the Scoring page.
CLOCK = "f:sc_clock"
MAP = "f:sc_map"


def open_designer(context, live_server, page, archived=False, second_map=False):
    stage = _run_stage()
    if archived:
        stage.league.tournament.is_archived = True
        stage.league.tournament.save()
    first = _map_with_two_checkpoints()
    if second_map:  # a speed bump on it, so the preview has a scoring element to draw
        first = line_doc(
            ["t0* t1 t2 t3 t4", ". . . . .", ". . . . ."],
            {
                (1, 0): {"checkpoint": True},
                (3, 0): {"speedbump": True},
                (4, 0): {"checkpoint": True},
            },
            extra_designs={f"t{n}": {"paths": {"west": "east", "east": "west"}} for n in range(5)},
        )
        first = {**first, "name": "CMS Final", "finished": True}
    RescueMapFactory(stage=stage, definition=first)
    if second_map:  # one checkpoint fewer: two stretches instead of three
        short = line_doc(
            ["t0* t1 t2 t3 t4", ". . . . ."],
            {(2, 0): {"checkpoint": True}},
            extra_designs={f"t{n}": {"paths": {"west": "east", "east": "west"}} for n in range(5)},
        )
        RescueMapFactory(
            stage=stage, name="Short", definition={**short, "name": "Short", "finished": True}
        )
    client = Client()
    client.force_login(_member(stage.league.tournament, TournamentMembership.Role.HOST))
    cookie = client.cookies[settings.SESSION_COOKIE_NAME].value
    context.add_cookies(
        [{"name": settings.SESSION_COOKIE_NAME, "value": cookie, "url": live_server.url}]
    )
    page.goto(stage_url("rescue:stage_judge_screen", stage))
    expect(page.locator("#jd-preview .rj-tile").first).to_be_visible()
    return page


@pytest.fixture
def designer(db, context, live_server, page):
    return open_designer(context, live_server, page)


def tile(page, ref):
    return page.locator(f'#jd-preview .jd-ot[data-ref="{ref}"]')


def arrangement(page):
    """What the preview draws: {ref: (x, y, w, h)} of the page and device on show."""
    return page.evaluate(
        """() => Object.fromEntries([...document.querySelectorAll('#jd-preview .rj-tile')].map(
            t => [t.dataset.ref, ['x', 'y', 'w', 'h'].map(k => Number(t.dataset[k]))]))"""
    )


def problems(page):
    """Why the draft's arrangements would be refused by the server (an empty list when none)."""
    return page.evaluate(
        """() => {
        const D = window.RCJDesigner, S = D.App.state(), info = S.data.bundle.tiles, out = [];
        Object.entries(S.doc.layouts).forEach(([pg, devices]) => Object.entries(devices).forEach(([dev, arr]) => {
          const rows = info.grid.rows[dev];
          arr.forEach((t, i) => {
            const lim = D.Layouts.limits(S.doc, info, t.ref);
            if (t.x < 0 || t.y < 0 || t.x + t.w > 12 || t.y + t.h > rows) out.push(pg + dev + ' outside ' + t.ref);
            if (t.w < lim.min[0] || t.w > lim.max[0] || t.h < lim.min[1] || t.h > lim.max[1]) out.push(pg + dev + ' limits ' + t.ref);
            arr.slice(i + 1).forEach(o => { if (D.Layouts.overlap(t, o)) out.push(pg + dev + ' overlap ' + t.ref + ' ' + o.ref); });
          });
        }));
        return out;
      }"""
    )


def cell_step(page):
    """Pixels between two cells, across and down (the preview may be scaled)."""
    boxes = [box_of(page.locator("#jd-preview .jd-cells > i").nth(i)) for i in (0, 1, 12)]
    return boxes[1]["x"] - boxes[0]["x"], boxes[2]["y"] - boxes[0]["y"]


def box_of(locator):
    """The box of a control the page may be drawing again (the server's preview answer redraws it)."""
    for _ in range(20):
        found = locator.bounding_box()
        if found:
            return found
        locator.page.evaluate(
            "() => new Promise(requestAnimationFrame)"
        )  # a frame, not a fixed wait
    raise AssertionError(f"{locator} is not on screen")


def drag(page, source, dx, dy, steps=6):
    """Press on `source` (a locator or a point) and release `dx` cells across and `dy` down."""
    sx, sy = cell_step(page)
    box = box_of(source)
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + dx * sx, y + dy * sy, steps=steps)
    page.mouse.up()


def first_group(page):
    return page.locator("#jd-pal .jd-pchip.grp").first.get_attribute("data-pal")


def test_the_tab_in_the_address_stays_on_a_reload(designer):
    page = designer
    page.get_by_role("tab", name="Blocks").click()
    expect(page.get_by_role("tab", name="Blocks")).to_have_attribute("aria-selected", "true")
    assert page.url.endswith("#blocks")
    page.reload()
    expect(page.get_by_role("tab", name="Blocks")).to_have_attribute("aria-selected", "true")
    expect(page.locator("#jd-panel-screen")).to_be_hidden()
    page.get_by_role("tab", name="Screen").click()
    expect(page.locator("#jd-preview .jd-ot").first).to_be_visible()


def test_a_dragged_chip_places_a_group_where_it_is_dropped_undo_takes_it_back_and_enter_places_it_in_the_first_free_spot(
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

    cell = box_of(page.locator("#jd-preview .jd-cells > i").nth(free[1] * 12 + free[0]))
    box = box_of(chip)
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.mouse.move(cell["x"] + 4, cell["y"] + 4, steps=8)
    page.mouse.up()

    expect(tile(page, ref)).to_have_count(1)
    expect(chip).to_have_class(re.compile("is-placed"))
    assert arrangement(page)[ref][:2] == free[:2]
    assert problems(page) == []
    expect(page.locator("#jd-undo")).to_have_attribute("title", re.compile("Place"))
    page.locator("#jd-undo").click()
    expect(tile(page, ref)).to_have_count(0)

    chip.focus()  # by keyboard: the first free spot
    page.keyboard.press("Enter")
    expect(tile(page, ref)).to_have_count(1)
    assert problems(page) == []


def test_a_move_onto_another_tile_is_refused_and_nothing_changes(designer):
    page = designer
    before = arrangement(page)
    (cx, cy, *_), (mx, my, *_) = before[CLOCK], before[MAP]
    drag(page, tile(page, CLOCK), mx - cx, my - cy)
    assert arrangement(page) == before
    expect(page.locator("#jd-say")).to_contain_text("taken")
    expect(page.locator("#jd-undo")).to_be_disabled()
    expect(page.locator("#jd-save")).to_be_disabled()


def test_a_resize_snaps_to_the_limits_of_the_tile_and_never_overlaps(designer):
    page = designer
    handle = tile(page, CLOCK).locator("[data-rh]")
    drag(page, handle, -20, -20)  # far below the smallest size
    assert arrangement(page)[CLOCK][2:] == [3, 2]
    drag(page, handle, 20, 20)  # far above the largest, and into the tiles around it
    w, h = arrangement(page)[CLOCK][2:]
    assert w <= 6 and h <= 3
    assert problems(page) == []


def test_shift_arrows_resize_a_tile_and_delete_removes_a_group_but_never_a_locked_tile(designer):
    page = designer
    before = arrangement(page)[MAP]
    tile(page, MAP).focus()
    page.keyboard.press("Shift+ArrowLeft")
    assert arrangement(page)[MAP][2] == before[2] - 1
    expect(page.locator("#jd-undo")).to_have_attribute("title", re.compile("Resize"))

    page.keyboard.press("Delete")
    expect(tile(page, MAP)).to_have_count(1)
    expect(page.locator("#jd-say")).to_contain_text("locked")
    page.keyboard.press("ArrowRight")  # a move into the tile beside it is refused, nothing changes
    assert problems(page) == []

    ref = first_group(page)
    tile(page, ref).focus()
    page.keyboard.press("Delete")
    expect(tile(page, ref)).to_have_count(0)
    expect(page.locator("#jd-undo")).to_have_attribute("title", re.compile("Remove"))


def test_the_stretches_tile_sits_below_the_clock_and_follows_it_and_cannot_be_moved_or_removed(
    designer,
):
    page = designer
    strip, clock = "f:sc_stretches", "f:sc_clock"
    land = arrangement(page)
    assert land[strip][:3] == [land[clock][0], land[clock][1] + land[clock][3], land[clock][2]]
    expect(tile(page, strip).locator("[data-rh], [data-rm]")).to_have_count(0)

    tile(page, strip).focus()
    page.keyboard.press("ArrowLeft")  # nothing moves it
    assert arrangement(page)[strip] == land[strip]
    page.keyboard.press("Delete")
    assert arrangement(page)[strip] == land[strip]
    expect(page.locator("#jd-say")).to_contain_text("Stretches tile is locked")

    tile(page, clock).focus()
    page.keyboard.press(
        "Shift+ArrowLeft"
    )  # the clock is a column narrower: the tile is too, still right below it
    after = arrangement(page)
    assert after[clock][2] == land[clock][2] - 1
    assert after[strip][:3] == [after[clock][0], after[clock][1] + after[clock][3], after[clock][2]]
    assert problems(page) == []

    page.get_by_role("button", name="Phone").click()
    page.get_by_role("button", name="Copy from tablet landscape").click()
    phone = arrangement(page)
    assert phone[strip][:3] == [phone[clock][0], phone[clock][1] + phone[clock][3], phone[clock][2]]
    assert problems(page) == []


def test_copying_the_tablet_landscape_arrangement_gives_a_valid_phone_arrangement(designer):
    page = designer
    page.get_by_role("button", name="Phone").click()
    page.get_by_role("button", name="Copy from tablet landscape").click()
    expect(page.locator('#jd-preview .rj-grid[data-device="phone"]')).to_be_visible()
    placed = arrangement(page)
    assert {CLOCK, MAP, "f:sc_runctl"} <= set(placed)
    assert problems(page) == []
    assert all(w >= 1 and x + w <= 12 for x, y, w, h in placed.values())
    page.locator("#jd-undo").click()
    expect(page.locator("#jd-undo")).to_be_disabled()


def test_fit_shows_a_tablet_whole_but_a_phone_fits_by_width_and_scrolls(designer):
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


def test_a_change_in_the_scrolled_phone_preview_keeps_where_it_was_scrolled(designer):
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


@pytest.mark.parametrize("width", [1280, 1920])
def test_the_designer_keeps_the_pages_default_width_and_fit_shows_the_frame_whole_in_the_room_left(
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


@pytest.mark.parametrize(
    ("device", "zoom"), [("Tablet landscape", "Fit"), ("Tablet portrait", "Fit"), ("Phone", "100%")]
)
def test_the_preview_card_is_as_big_as_its_frame_and_the_inspector_is_left_of_it(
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


def test_try_it_opens_the_page_full_screen_closes_with_escape_and_a_tap_works(designer):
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


def test_the_try_it_frame_keeps_its_size_when_a_group_appears_and_the_tiles_keep_their_cells(
    designer,
):
    """A device frame is one size per device (the designer's own), scaled once to the window: answering Checkpoint
    reached shows the evacuation group inside the frame, in its own cells, and nothing around it moves."""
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
    assert before["size"] == preview  # the same frame as the designer's preview
    assert "g:sc_last" not in before["rows"]

    overlay.locator('[data-op="yes"]').first.click()  # Checkpoint reached: the zone group shows
    expect(overlay.locator('.rj-tile[data-ref="g:sc_last"]')).to_have_count(1)
    after = page.evaluate(measure)
    assert after["size"] == before["size"] and after["scale"] == before["scale"]
    assert after["stage"] == before["stage"]
    assert {k: v for k, v in after["rows"].items() if k != "g:sc_last"} == before["rows"]


def test_the_map_picker_redraws_the_preview_and_try_it_on_another_map_inside_the_same_frame(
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
    # the map is drawn as the map builder draws it (its PNG), not as an empty grid
    picture = page.locator("#jd-preview .rj-img")
    expect(picture).to_have_attribute(
        "src", re.compile(r"/rescue/maps/\d+/png/\?detail=2&floor=0$")
    )
    page.wait_for_function(
        "() => { const i = document.querySelector('#jd-preview .rj-img'); return i && i.complete && i.naturalWidth > 0; }"
    )
    page.get_by_role("button", name="Try it").click()
    overlay = page.get_by_role("dialog")
    first = page.evaluate(frame)
    assert dots(overlay) == 3
    # the edit view draws the map as Try it does: the same picture, and the same elements in the same places (its
    # taps are off), with no sample tiles and the same frame round the stretch
    snapshot = """root => ({
        tiles: Object.fromEntries([...root.querySelectorAll('.rj-maptile')].map(e => [e.dataset.id || '?', e.getAttribute('style')])),
        frame: [...root.querySelectorAll('.rj-frame-tile')].map(e => e.getAttribute('style')),
        picture: (root.querySelector('.rj-img') || {}).getAttribute('src'),
    })"""
    in_preview = page.locator("#jd-preview .rj-mapwrap").evaluate(snapshot)
    in_try_it = overlay.locator(".rj-mapwrap").evaluate(snapshot)
    assert in_preview["tiles"] and "?" not in in_preview["tiles"]
    assert in_preview == in_try_it
    assert page.locator("#jd-preview .rj-maptile[disabled]").count() == len(in_preview["tiles"])
    expect(overlay.locator(".rj-img")).to_have_attribute(
        "src", re.compile(r"/png/\?detail=2&floor=0$")
    )

    overlay.get_by_role(
        "button", name=re.compile("^Map:")
    ).click()  # the pick list of the overlay's header
    overlay.get_by_label("Short").check()
    expect(overlay.locator(".rj-rounds .rj-dot")).to_have_count(2)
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


def test_the_toolbar_is_one_row_from_the_left_with_icon_buttons(designer):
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


def test_choosing_the_empty_screen_in_the_template_list_asks_then_replaces_the_screen_and_undo_takes_it_back(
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


def test_a_new_template_is_added_to_the_list_from_the_screen_on_show(designer):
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


def test_the_clock_tile_lists_the_time_inputs_and_the_choice_is_one_for_the_screen(designer):
    page = designer
    tile(page, CLOCK).click()
    picker = page.locator("#jd-insp").get_by_label("Time input")
    expect(picker).to_have_value("")  # the default: the rules' first Time input
    expect(picker.locator("option")).to_have_count(2)  # the default and the world's one Time input
    picker.select_option(index=1)
    expect(page.locator("#jd-undo")).to_have_attribute("title", re.compile("Link the clock to"))
    assert page.evaluate("() => RCJDesigner.App.api.doc().clock.link.input") == "time1"
    tile(page, "f:sc_runctl").click()
    tile(page, CLOCK).click()
    expect(page.locator("#jd-insp").get_by_label("Time input")).to_have_value("time1")
    page.locator("#jd-undo").click()
    assert page.evaluate("() => RCJDesigner.App.api.doc().clock") is None


def test_a_saved_arrangement_is_the_one_a_reload_shows(designer):
    page = designer
    tile(page, MAP).focus()
    page.keyboard.press("Shift+ArrowLeft")
    arranged = arrangement(page)
    page.locator("#jd-save").click()
    expect(page.locator("#jd-status")).to_contain_text("Saved")
    page.reload()
    expect(page.locator("#jd-preview .jd-ot").first).to_be_visible()
    assert arrangement(page) == arranged


def test_a_change_made_while_a_save_is_out_stays_unsaved(designer):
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


def test_a_card_the_organizer_closed_stays_closed_and_one_with_no_work_starts_closed(designer):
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
    row = RescueJudgeScreenTemplate.objects.get(name="Rescue Line 2026")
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


def test_a_template_opens_in_the_designer_and_keeps_a_moved_tile_and_a_new_name(library_designer):
    page = library_designer
    row = page.row
    expect(page.locator("#jd-save")).to_have_text("Save template")
    expect(page.locator("#jd-facts").get_by_label("Name")).to_have_value("Rescue Line 2026")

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


def test_an_archived_tournament_says_it_is_read_only_and_offers_no_editing(
    db, context, live_server, page
):
    page = open_designer(context, live_server, page, archived=True)
    expect(page.locator("#jd-status")).to_have_text("Archived: read only")
    expect(page.locator("#jd-save")).to_be_hidden()


def test_a_templates_score_actions_and_what_feeds_them_cannot_be_changed(library_designer):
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


def test_a_selected_review_tile_does_not_pull_the_designer_back_to_the_review_page(designer):
    designer.get_by_role("button", name="Review and sign").click()
    tile(designer, "f:rv_list").click()
    expect(designer.locator("#jd-inspector, .jd-insp").first).to_contain_text("What was scored")

    designer.get_by_role("button", name="Start", exact=True).click()
    expect(designer.locator('#jd-preview .rj-tile[data-ref="f:st_clock"]')).to_be_visible()
