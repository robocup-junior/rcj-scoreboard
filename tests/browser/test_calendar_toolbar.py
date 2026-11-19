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
