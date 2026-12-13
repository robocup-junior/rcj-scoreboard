"""Calendar toolbar (#553, rounds 3 and 4): the Day drop-down changes the grid in place, the info
button holds the help and the legend, the Publish pop-up sits inside the screen, open and closed
times save each stroke, and Publish lists the public placeholder settings only when they apply."""

import datetime as dt
import re
import zoneinfo

import pytest
from playwright.sync_api import expect

from core.fields.locations import room
from core.models import TeamEvent
from tests.browser.picklist import pick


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

    day_picker = page.locator("[data-day-select]")
    pick(day_picker, value=second.isoformat())
    expect(page.locator(".cal2-ev", has_text="Day two briefing")).to_be_visible()
    expect(page.locator(".cal2-dtitle")).to_have_count(1)
    expect(day_picker.locator("[data-pl-pop-btn]")).to_have_attribute("aria-expanded", "false")
    pick(day_picker, value="tour")
    # Both tournament days side by side; the smoke matches' day (today) is outside them.
    expect(page.locator(".cal2-dtitle:not(.outside)")).to_have_count(2)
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
    page.get_by_role("menuitem", name="Publish the selected", exact=True).click()
    popup = page.locator("#cal2-publish")
    expect(popup).to_be_visible()
    box = popup.bounding_box()
    assert box["x"] >= 0 and box["y"] >= 0
    assert popup.evaluate("e => e.matches(':modal')")  # the page behind is dimmed and inert
    assert box["x"] + box["width"] <= size[0] and box["y"] + box["height"] <= size[1]
    assert abs((box["x"] + box["width"] / 2) - size[0] / 2) < 2  # centred
    expect(popup.locator('[data-pub-notice="now"]')).to_be_in_viewport()


def test_each_open_and_closed_times_stroke_saves_at_once_and_the_button_ends_the_mode(
    host_page, smoke
):
    from core.tests.factories import FieldFactory
    from soccer.models import FieldHoursDay

    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    t = smoke.tournament
    t.day_starts_at, t.day_ends_at = dt.time(8), dt.time(18)  # a full day to paint on
    t.save(update_fields=["day_starts_at", "day_ends_at"])
    table = FieldFactory(tournament=t, name="Paint table")
    page.goto(f"/t/{t.slug}/calendar/?view=calendar&day={t.start_date.isoformat()}")
    button = page.get_by_role("button", name="Open & closed times…")
    button.click()
    bar = page.locator("[data-hours-bar]")
    expect(bar).to_be_visible()
    expect(bar.get_by_role("button", name="Done")).to_have_count(0)

    head = page.locator(".cal2-lh", has_text="Paint table").bounding_box()
    body = page.locator(".cal2-dbody").first.bounding_box()
    x = head["x"] + head["width"] / 2
    page.mouse.move(x, body["y"] + 60)
    page.mouse.down()
    page.mouse.move(x, body["y"] + 180, steps=8)
    page.mouse.up()
    expect(page.locator("[data-toast]")).to_contain_text("Saved · Paint table: open")
    assert FieldHoursDay.objects.filter(field=table).exists()

    button.click()  # the same button ends the mode
    expect(bar).to_be_hidden()
    expect(button).to_have_attribute("aria-pressed", "false")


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


def test_remove_all_reminders_asks_on_top_of_the_reminders_dialog(host_page, smoke):
    from core.notifications.models import ReminderRule

    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    ev = item(smoke, "Briefing R", smoke.tournament.start_date, 10)
    rule = ReminderRule.objects.create(
        tournament=smoke.tournament, item_key=f"event:{ev.pk}", reminders=[{"before": 30}]
    )
    page.goto(
        f"/t/{smoke.tournament.slug}/calendar/?view=list&day={smoke.tournament.start_date.isoformat()}"
    )
    page.locator(f'[data-item="event:{ev.pk}"] [data-row-select]').check()
    page.locator("[data-rem-btn]").click()
    dialog = page.locator("#cal2-rem")
    now = dialog.locator("[data-rem-now]")
    expect(now).to_contain_text("(from its own reminders)")
    assert ": none" not in now.text_content()

    dialog.get_by_role("button", name="Remove all reminders").click()
    question = page.locator(".rcj-dialog", has_text="Remove all reminders?")
    expect(question).to_be_visible()
    question.get_by_role("button", name="Remove all reminders").click()

    expect(page.locator("[data-toast]")).to_have_text("Saved the reminders")
    expect(now).to_contain_text(": none (from its own reminders)")
    rule.refresh_from_db()
    assert rule.reminders == []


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


def test_the_public_placeholder_settings_show_only_for_a_match_with_an_open_side(host_page, smoke):
    from core.tests.factories import FieldFactory
    from soccer.tests.factories import MatchFactory

    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    t = smoke.tournament
    at = dt.datetime.combine(t.start_date, dt.time(10), tzinfo=zoneinfo.ZoneInfo(t.timezone))
    field = FieldFactory(tournament=t, name="Final table")
    known = MatchFactory(stage=smoke.stage, field=field, scheduled_start=at)
    open_side = MatchFactory(
        stage=smoke.stage,
        field=field,
        scheduled_start=at + dt.timedelta(hours=1),
        away_team=None,
        away_placeholder="Winner of SF1",
    )
    page.goto(f"/t/{t.slug}/calendar/?view=list&day={t.start_date.isoformat()}")
    winner = page.get_by_role("menuitem", name="Public: show 'Winner of …'")
    undecided = page.get_by_role("menuitem", name="Public: show 'Opponent to be decided'")

    page.locator(f'[data-item="match:{known.pk}"] [data-row-select]').check()
    page.locator("[data-pub-open]").click()
    expect(page.get_by_role("menuitem", name="Publish the selected", exact=True)).to_be_visible()
    expect(winner).to_be_hidden()
    expect(undecided).to_be_hidden()

    page.keyboard.press("Escape")
    page.locator(f'[data-item="match:{open_side.pk}"] [data-row-select]').check()
    page.locator("[data-pub-open]").click()
    expect(winner).to_be_visible()
    expect(undecided).to_be_visible()


def test_the_filter_card_is_as_wide_as_the_grid_after_a_resize_and_a_reset(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    page.goto(f"/t/{smoke.tournament.slug}/calendar/?view=calendar")
    card, grid = page.locator(".cal2-filtercard"), page.locator("[data-calendar-host]")

    def same_width():
        a, b = card.bounding_box(), grid.bounding_box()
        return abs(a["x"] - b["x"]) < 1 and abs(a["width"] - b["width"]) < 1

    assert same_width()
    grid.evaluate("e => { e.style.width = '640px'; }")  # as the corner drag leaves it
    page.wait_for_function("document.querySelector('.cal2-filtercard').offsetWidth === 640")
    assert same_width()
    page.locator("[data-grid-reset]").click()
    page.wait_for_function("document.querySelector('.cal2-filtercard').offsetWidth > 640")
    assert same_width()


def test_fields_and_rooms_columns_fill_the_width_under_a_full_width_card(host_page, smoke):
    from django.urls import reverse

    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    page.goto(reverse("tournament:locations", kwargs={"slug": smoke.tournament.slug}))
    card = page.locator(".cal2-filtercard").bounding_box()
    grid = page.locator("[data-calendar-host]").bounding_box()
    main = page.locator(".cal2").bounding_box()
    assert abs(card["width"] - grid["width"]) < 1 and abs(grid["width"] - main["width"]) < 1
    last = page.locator(".cal2-col").last.bounding_box()
    assert grid["x"] + grid["width"] - (last["x"] + last["width"]) < 12  # no empty area right


def test_the_grid_is_drawn_once_when_the_list_gives_way_to_it_and_again_for_a_new_width(
    host_page, smoke
):
    """The resize observer drew the grid a second time 300 ms after the switch from the List, though
    its width had not changed: every card was replaced a moment after it showed (a screenshot or
    click on one failed at random). A new width still draws it again."""
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    item(smoke, "Briefing A", smoke.tournament.start_date, 10)
    page.goto(f"/t/{smoke.tournament.slug}/calendar/?view=list")
    page.evaluate(
        """() => {
            const host = document.querySelector('[data-calendar-host]');
            window.__draws = 0;
            new MutationObserver((records) => {
                for (const r of records) for (const n of r.addedNodes) {
                    if (n.matches && n.matches('.cal2-cal')) window.__draws++;
                }
            }).observe(host, { childList: true });
            // Created after the page's own observer, so it is told in the same frame, after it.
            window.__reports = 0;
            new ResizeObserver(() => window.__reports++).observe(host);
            return new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
        }"""
    )
    reports = page.evaluate("window.__reports")  # the hidden grid may be reported once at the start
    now = dt.datetime.now(dt.UTC)
    page.clock.install(time=now)
    page.clock.pause_at(now + dt.timedelta(seconds=1))  # the observer's 300 ms wait runs on run_for

    page.locator('[data-view-btn="calendar"]').click()
    expect(page.locator(".cal2-cal")).to_be_visible()
    page.wait_for_function(f"window.__reports > {reports}")
    page.clock.run_for(1000)
    assert page.evaluate("window.__draws") == 1

    reports = page.evaluate("window.__reports")
    page.locator("[data-calendar-host]").evaluate("e => { e.style.width = '640px'; }")
    page.wait_for_function(f"window.__reports > {reports}")
    page.clock.run_for(1000)
    assert page.evaluate("window.__draws") == 2
