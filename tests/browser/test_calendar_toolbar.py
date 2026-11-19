"""Calendar round 3 (#553): the toolbar's Day drop-down changes the grid in place, the info
button holds the help and the legend, and the Publish pop-up sits inside the screen."""

import datetime as dt
import re
import zoneinfo

import pytest
from playwright.sync_api import expect

from core.locations import room
from core.models import TeamEvent


def item(smoke, name, day, hour):
    t = smoke.tournament
    start = dt.datetime.combine(day, dt.time(hour), tzinfo=zoneinfo.ZoneInfo(t.timezone))
    ev = TeamEvent.objects.create(
        tournament=t, name=name, starts_at=start, ends_at=start + dt.timedelta(minutes=30)
    )
    ev.fields.set([room(t, "Main hall")])
    ev.leagues.set([smoke.league])
    return ev


def two_days(smoke):
    t = smoke.tournament
    t.end_date = t.start_date + dt.timedelta(days=1)
    t.save()
    return t.start_date, t.end_date


def test_choosing_a_day_from_the_drop_down_changes_the_grid_in_place(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    first, second = two_days(smoke)
    item(smoke, "Day two briefing", second, 10)
    page.goto(f"/t/{smoke.tournament.slug}/calendar/?view=calendar&day={first.isoformat()}")
    page.evaluate("window.__noReload = 1")
    expect(page.locator(".cal2-ev", has_text="Day two briefing")).to_have_count(0)

    page.locator("[data-day-select]").select_option(second.isoformat())
    expect(page.locator(".cal2-ev", has_text="Day two briefing")).to_be_visible()
    expect(page.locator(".cal2-dtitle")).to_have_count(1)
    page.locator("[data-day-select]").select_option("tour")
    expect(page.locator(".cal2-dtitle")).to_have_count(2)  # both days side by side
    assert page.evaluate("window.__noReload") == 1


def test_the_info_button_shows_the_help_and_the_legend(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    page.goto(f"/t/{smoke.tournament.slug}/calendar/?view=calendar")
    legend = page.locator(".cal2-help .cal2-legend")
    expect(legend).to_be_hidden()
    page.get_by_label("Help and legend").click()
    expect(legend).to_be_visible()
    expect(legend).to_contain_text("blocked field range")
    expect(page.locator(".cal2-help")).to_contain_text("Shift-click selects")
    page.keyboard.press("Escape")
    expect(legend).to_be_hidden()


@pytest.mark.parametrize("size", [(1600, 1000), (390, 844)])
def test_the_publish_popup_is_centred_inside_the_screen(host_page, smoke, size):
    page = host_page
    page.set_viewport_size({"width": size[0], "height": size[1]})
    ev = item(smoke, "Briefing A", smoke.tournament.start_date, 10)
    page.goto(
        f"/t/{smoke.tournament.slug}/calendar/?view=list&day={smoke.tournament.start_date.isoformat()}"
    )
    page.locator(f'[data-item="event:{ev.pk}"] [data-row-select]').check()
    opener = page.locator("[data-pub-open]")
    expect(opener).to_have_text(re.compile(r"Publish\s*1\s*▾"))
    opener.click()
    page.get_by_role("menuitem", name="Publish the selected").click()
    popup = page.locator("#cal2-publish")
    expect(popup).to_be_visible()
    box = popup.bounding_box()
    assert box["x"] >= 0 and box["y"] >= 0
    assert popup.evaluate("e => e.matches(':modal')")  # the page behind is dimmed and inert
    assert box["x"] + box["width"] <= size[0] and box["y"] + box["height"] <= size[1]
    assert abs((box["x"] + box["width"] / 2) - size[0] / 2) < 2  # centred
    expect(popup.locator('[data-pub-notice="now"]')).to_be_in_viewport()


def test_hours_mode_ends_with_done(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    page.goto(f"/t/{smoke.tournament.slug}/calendar/?view=calendar")
    page.locator("[data-paint-btn]").click()
    bar = page.locator("[data-hours-bar]")
    expect(bar).to_be_visible()
    bar.get_by_role("button", name="Done").click()
    expect(bar).to_be_hidden()
    expect(page.locator("[data-paint-btn]")).to_have_attribute("aria-pressed", "false")


def test_default_grid_size_says_so(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    page.goto(f"/t/{smoke.tournament.slug}/calendar/?view=calendar")
    host = page.locator("[data-calendar-host]")
    host.evaluate("e => { e.style.width = '600px'; e.style.height = '300px'; }")
    page.locator("[data-grid-reset]").click()
    expect(page.locator("[data-toast]")).to_have_text("Grid size reset to the default")
    assert host.evaluate("e => e.style.width + e.style.height") == ""


def test_reminders_open_as_a_modal_without_an_empty_bullet(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 390, "height": 844})
    ev = item(smoke, "Briefing A", smoke.tournament.start_date, 10)
    page.goto(
        f"/t/{smoke.tournament.slug}/calendar/?view=list&day={smoke.tournament.start_date.isoformat()}"
    )
    page.locator(f'[data-item="event:{ev.pk}"] [data-row-select]').check()
    page.locator("[data-rem-btn]").click()
    dialog = page.locator("#cal2-rem")
    expect(dialog).to_be_visible()
    assert dialog.evaluate("e => e.matches(':modal')")
    summary = dialog.locator("[data-rem-summary]")
    expect(summary.locator("li").first).not_to_have_text("")
    expect(summary.locator("li", has_text="This will:")).to_have_count(0)
    box = dialog.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= 390 and box["y"] + box["height"] <= 844
    dialog.get_by_role("button", name="Close").click()
    expect(dialog).to_be_hidden()


def test_on_a_phone_the_tools_fold_behind_one_button(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(f"/t/{smoke.tournament.slug}/calendar/?view=calendar")
    select_area = page.locator("[data-select-area]")
    expect(select_area).to_be_hidden()
    expect(page.get_by_label("Help and legend")).to_be_visible()
    page.locator("[data-tools-btn]").click()
    expect(page.locator("[data-tools-btn]")).to_have_attribute("aria-expanded", "true")
    expect(select_area).to_be_visible()
    page.set_viewport_size({"width": 1600, "height": 1000})
    expect(page.locator("[data-tools-btn]")).to_be_hidden()
