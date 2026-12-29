"""The Run clock, Stretches and stretch group tiles of the judge screen designer: each is placed and sized on its own, the
clock holds to its content (height and the ▶ whole inside), and neither the clock nor Stretches can be removed."""

import pytest
from django.conf import settings
from django.test import Client
from playwright.sync_api import expect

from core.models import TournamentMembership
from rescue.judge.layouts import CLOCK_HEIGHT
from rescue.tests.rules_helpers import stage_url
from rescue.tests.views_helpers import _member, _run_stage
from tests.browser.designer_pages import (
    CLOCK,
    MAP,
    arrangement,
    draft,
    drag,
    fresh,
    limits,
    problems,
    scale,
    settled,
    stages,
    tile,
)
from tests.browser.judge_pages import open_designer

pytestmark = pytest.mark.usefixtures("loop_screens")


@pytest.fixture
def designer(db, context, live_server, page):
    return open_designer(context, live_server, page)


def _the_clock_and_the_stretches_tile_move_and_resize_each_on_its_own(designer):
    page = designer
    strip = "f:sc_stretches"
    land = arrangement(page)

    tile(page, CLOCK).focus()
    page.keyboard.press("Shift+ArrowLeft")  # a narrower clock: the other tile is as it was
    settled(page, CLOCK, w=land[CLOCK][2] - 8)
    page.keyboard.press("Shift+ArrowDown")  # a taller clock: the same
    settled(page, CLOCK, h=land[CLOCK][3] + 8)
    assert arrangement(page)[strip] == land[strip]

    tile(page, strip).focus()
    page.keyboard.press("Shift+ArrowLeft")
    settled(page, strip, w=land[strip][2] - 8)
    page.keyboard.press("ArrowDown")  # the tile moves alone, in the free row under it
    settled(page, strip, y=land[strip][1] + 8)
    moved = arrangement(page)
    assert moved[CLOCK] == [land[CLOCK][0], land[CLOCK][1], land[CLOCK][2] - 8, land[CLOCK][3] + 8]
    assert moved[strip] == [
        land[strip][0],
        land[strip][1] + 8,
        land[strip][2] - 8,
        land[strip][3],
    ]
    assert problems(page) == []

    page.get_by_role("button", name="Phone").click()
    page.get_by_role("button", name="Copy from tablet landscape").click()
    assert {CLOCK, strip} <= set(arrangement(page)) and problems(page) == []


def play_button_inside_the_clock(page):
    """How far (px on screen) the ▶ button's right edge is inside the clock tile's edge; negative: cut off."""
    return page.evaluate(
        """() => {
          const t = document.querySelector('#jd-preview .rj-tile[data-ref="f:sc_clock"]');
          return t.getBoundingClientRect().right - t.querySelector(".rj-icon").getBoundingClientRect().right;
        }"""
    )


def _the_clock_shrinks_to_its_content_height_and_stops_narrowing_where_the_play_button_still_fits(
    designer, alt
):
    """A drag past the content (with Alt too) stops at the measured least: as tall as the content, as wide as the ▶ and
    the tile's inner padding need, the button whole inside the tile."""
    page = designer
    drag(page, tile(page, CLOCK).locator("[data-rh]"), -2000, -2000, alt=alt)
    least = limits(page, CLOCK)["min"]
    settled(page, CLOCK, w=least[0], h=least[1])
    assert least[0] % 8 == 0 and least[0] > 248 - 1  # rounded up to the snap, never down
    k = scale(page)
    assert (
        play_button_inside_the_clock(page) >= 4 * k - 0.5
    )  # the tile's inner padding is left of it
    content = page.evaluate(
        """() => RCJDesigner.Layouts.measure(RCJDesigner.App.state().doc, "f:sc_clock", 400)"""
    )
    assert least[1] == content  # no spare height
    assert problems(page) == []


def _the_clock_cannot_be_made_smaller_than_its_content_by_keyboard_or_inspector(designer):
    page = designer
    drag(page, tile(page, CLOCK).locator("[data-rh]"), -2000, -2000)
    least = limits(page, CLOCK)["min"]
    settled(page, CLOCK, w=least[0], h=least[1])
    tile(page, CLOCK).focus()
    page.keyboard.press("Shift+ArrowLeft")
    page.keyboard.press("Shift+ArrowUp")
    expect(page.locator("#jd-say")).to_contain_text("px wide and")
    tile(page, CLOCK).click()
    page.locator('#jd-insp [data-f="w"]').fill(str(least[0] - 40))
    page.locator('#jd-insp [data-f="w"]').press("Tab")
    page.locator('#jd-insp [data-f="h"]').fill("40")
    page.locator('#jd-insp [data-f="h"]').press("Tab")
    assert draft(page, [CLOCK])[CLOCK][2:] == least  # nothing got smaller
    assert problems(page) == []


def _a_clock_below_its_content_is_a_must_fix_that_blocks_save(designer):
    page = designer
    page.evaluate(
        """() => RCJDesigner.App.api.commit("Shrink", () => {
          const t = RCJDesigner.App.api.doc().layouts.scoring.land.find(t => t.ref === "f:sc_clock");
          t.w = 200; t.h = 60;
        })"""
    )
    expect(
        page.locator("#jd-cards .jd-check", has_text="its content needs at least")
    ).to_have_count(1)
    expect(page.locator("#jd-save")).to_be_disabled()


def _moving_and_resizing_the_clock_the_stretches_tile_or_the_stretch_group_leaves_the_others(
    designer, ref
):
    """The three are not linked in any way: each is placed and sized on its own."""
    page = designer
    three = [CLOCK, "f:sc_stretches", "g:sc_stretch"]
    others = [r for r in three if r != ref]
    before = draft(page, three)

    tile(page, ref).focus()
    page.keyboard.press("Shift+ArrowLeft")  # narrower
    settled(page, ref, w=before[ref][2] - 8)
    page.keyboard.press("ArrowLeft")  # and 8 px to the left, free space
    settled(page, ref, x=before[ref][0] - 8)

    after = draft(page, three)
    assert after[ref] == [before[ref][0] - 8, before[ref][1], before[ref][2] - 8, before[ref][3]]
    assert {r: after[r] for r in others} == {r: before[r] for r in others}
    assert problems(page) == []


def _the_clock_and_the_stretches_tile_cannot_be_removed(designer, ref):
    page = designer
    before = arrangement(page)
    expect(tile(page, ref).locator("[data-rm]")).to_have_count(0)
    expect(tile(page, ref).locator("[data-rh]")).to_have_count(1)
    tile(page, ref).focus()
    page.keyboard.press("Delete")
    expect(page.locator("#jd-say")).to_contain_text("locked")
    assert arrangement(page) == before


def _the_clock_and_stretches_tiles_shrink_to_their_content_and_no_further(designer, ref):
    """The least height of the two tiles is what their real content measures at the tile's width."""
    page = designer
    drag(page, tile(page, ref).locator("[data-rh]"), -2000, -2000)
    least = limits(page, ref, limits(page, ref)["min"][0])["min"]
    settled(page, ref, w=least[0], h=least[1])
    clipped = page.evaluate(
        """(ref) => {
          const t = document.querySelector(`#jd-preview .rj-tile[data-ref="${ref}"]`);
          return t.scrollHeight - t.clientHeight;
        }""",
        ref,
    )
    assert clipped <= 0  # the content fits
    assert problems(page) == []


def _the_default_clock_height_holds_the_clock_on_every_device(designer):
    """`layouts.CLOCK_HEIGHT` is the clock's height in a default arrangement: not below what it measures on any device."""
    least = designer.evaluate(
        """() => { const D = RCJDesigner, S = D.App.state();
          return Object.fromEntries(D.Layouts.DEVICES.map(d => [d, D.Layouts.limits(S.doc, S.data.bundle.tiles, "f:sc_clock", 336, d).min]));
        }"""
    )
    assert all(h <= CLOCK_HEIGHT for _, h in least.values()), least


def _the_inspectors_fields_keep_the_focus_and_a_typed_value_goes_to_its_own_tile(designer):
    page = designer
    before = arrangement(page)
    tile(page, MAP).click()
    width = page.locator('#jd-insp [data-f="w"]')
    width.focus()
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")  # the field still has the focus: the tile is not moved
    settled(page, MAP, w=before[MAP][2] - 16, y=before[MAP][1])
    expect(width).to_be_focused()
    page.keyboard.press("Tab")
    expect(page.locator('#jd-insp [data-f="h"]')).to_be_focused()

    width.fill(str(before[MAP][2] - 24))
    tile(page, CLOCK).click()  # before the field reported its change
    settled(page, MAP, w=before[MAP][2] - 24)
    assert arrangement(page)[CLOCK] == before[CLOCK]


def _a_tile_keeps_the_keyboard_focus_when_the_preview_answers(designer):
    page = designer
    before = arrangement(page)[MAP]
    tile(page, MAP).focus()
    for step in (1, 2):
        with page.expect_response(lambda r: r.request.method == "POST"):
            page.keyboard.press("Shift+ArrowLeft")
        settled(page, MAP, w=before[2] - 8 * step)
        expect(tile(page, MAP)).to_be_focused()


def _the_first_click_after_a_typed_size_reaches_its_button(designer):
    page = designer
    tile(page, MAP).click()
    width = page.locator('#jd-insp [data-f="w"]')
    width.fill(str(int(width.input_value()) - 24))
    page.get_by_role("button", name="Phone").click()
    expect(page.locator('#jd-preview .rj-grid[data-device="phone"]')).to_be_visible()


def _a_check_clicked_on_another_tab_draws_a_screen_tab_not_opened_yet(designer):
    page = designer
    page.get_by_role("tab", name="Blocks").click()
    page.reload()
    page.evaluate("RCJDesigner.App.api.jump('tile:f:sc_map@port/scoring')")
    expect(tile(page, MAP)).to_be_visible()


def test_the_clock_and_stretches_tiles_hold_their_content_and_move_on_their_own(designer):
    """One designer world for the Run clock, Stretches and stretch group tiles."""

    def cannot_be_removed(page):
        for ref in (CLOCK, "f:sc_stretches"):
            _the_clock_and_the_stretches_tile_cannot_be_removed(page, ref)

    def clock_shrinks(page):
        for i, alt in enumerate((False, True)):
            if i:
                fresh(page)
            _the_clock_shrinks_to_its_content_height_and_stops_narrowing_where_the_play_button_still_fits(
                page, alt
            )

    stages(
        designer,
        _the_default_clock_height_holds_the_clock_on_every_device,
        cannot_be_removed,
        _the_clock_and_the_stretches_tile_move_and_resize_each_on_its_own,
        lambda page: (
            _moving_and_resizing_the_clock_the_stretches_tile_or_the_stretch_group_leaves_the_others(
                page, "g:sc_stretch"
            )
        ),
        clock_shrinks,
        lambda page: _the_clock_and_stretches_tiles_shrink_to_their_content_and_no_further(
            page, "f:sc_stretches"
        ),
        _the_clock_cannot_be_made_smaller_than_its_content_by_keyboard_or_inspector,
        _a_clock_below_its_content_is_a_must_fix_that_blocks_save,
    )


def test_the_focus_stays_where_the_organizer_put_it_while_the_page_redraws(designer):
    stages(
        designer,
        _the_inspectors_fields_keep_the_focus_and_a_typed_value_goes_to_its_own_tile,
        _a_tile_keeps_the_keyboard_focus_when_the_preview_answers,
        _the_first_click_after_a_typed_size_reaches_its_button,
        _a_check_clicked_on_another_tab_draws_a_screen_tab_not_opened_yet,
    )


def _a_bundled_screen_is_valid_and_its_map_tile_starts_at_the_sample_maps_height(
    db, context, live_server, page, stage_type
):
    """A stage with no map draws the template's sample: its Map tile starts at the sample map's height at its width."""
    stage = _run_stage(stage_type=stage_type)
    client = Client()
    client.force_login(_member(stage.league.tournament, TournamentMembership.Role.HOST))
    cookie = client.cookies[settings.SESSION_COOKIE_NAME].value
    context.add_cookies(
        [{"name": settings.SESSION_COOKIE_NAME, "value": cookie, "url": live_server.url}]
    )
    page.goto(stage_url("rescue:stage_judge_screen", stage))
    expect(page.locator("#jd-preview .rj-tile").first).to_be_visible()
    assert problems(page) == []
    off = page.evaluate(
        """() => {
          const D = window.RCJDesigner, S = D.App.state(), info = S.data.bundle.tiles;
          return Object.entries(S.doc.layouts.scoring).map(([dev, arr]) => {
            const t = arr.find(x => x.ref === "f:sc_map");
            return [dev, t.h, Math.ceil(window.RCJDesigner.Layouts.measure(S.doc, t.ref, t.w, dev) / 8) * 8];
          }).filter(([, have, least]) => have !== least);
        }"""
    )
    assert off == []


def test_a_bundled_screen_is_valid_and_its_map_tile_starts_at_the_sample_maps_height(
    db, context, live_server, page
):
    for stage_type in ("line", "maze"):
        _a_bundled_screen_is_valid_and_its_map_tile_starts_at_the_sample_maps_height(
            db, context, live_server, page, stage_type
        )
