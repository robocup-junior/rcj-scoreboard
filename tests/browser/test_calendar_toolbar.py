"""Calendar toolbar and publish menu (#553, rounds 2 to 4, MAIL-C a, PB-018). Two flows, one page
load each: the calendar view's chrome (info button, grid size, open and closed times, Day drop-down,
phone tools, Fields & rooms) and the list view's selection menus (Publish pop-up, Reminders, the
public placeholder settings, reopening the pop-up, what the public sees, and the one-draw switch
from the list to the grid)."""

import datetime as dt
import re
import zoneinfo

from django.urls import reverse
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


def test_the_toolbar_and_grid_chrome_on_the_calendar_view(host_page, smoke):
    """Info button, grid size, open and closed times, Day drop-down and the phone's tools fold on
    one load (a reload would drop the ``__noReload`` flag), then Fields & rooms."""
    from core.tests.factories import FieldFactory
    from soccer.models import FieldHoursDay

    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    t = smoke.tournament
    first, second = t.start_date, t.start_date + dt.timedelta(days=1)
    t.end_date = second
    t.day_starts_at, t.day_ends_at = dt.time(8), dt.time(18)  # a full day to paint on
    t.save()
    item(smoke, "Day two briefing", second, 10)
    table = FieldFactory(tournament=t, name="Paint table")
    page.goto(f"/t/{t.slug}/calendar/?view=calendar&day={first.isoformat()}")
    page.evaluate("window.__noReload = 1")

    # Stage info button: the help and the legend.
    legend = page.locator(".cal2-help .cal2-legend")
    expect(legend).to_be_hidden()
    page.get_by_label("Help and legend").click()
    expect(legend).to_be_visible()
    expect(legend).to_contain_text("blocked field range")
    expect(page.locator(".cal2-help")).to_contain_text("Shift-click selects")
    page.keyboard.press("Escape")
    expect(legend).to_be_hidden()

    # Stage grid size: the filter card is as wide as the grid after a resize and a reset, and the
    # reset says so.
    card, grid = page.locator(".cal2-filtercard"), page.locator("[data-calendar-host]")

    def same_width():
        a, b = card.bounding_box(), grid.bounding_box()
        return abs(a["x"] - b["x"]) < 1 and abs(a["width"] - b["width"]) < 1

    assert same_width()
    grid.evaluate("e => { e.style.width = '640px'; e.style.height = '300px'; }")  # the corner drag
    page.wait_for_function("document.querySelector('.cal2-filtercard').offsetWidth === 640")
    assert same_width()
    page.locator("[data-grid-reset]").click()
    page.wait_for_function("document.querySelector('.cal2-filtercard').offsetWidth > 640")
    assert same_width()
    expect(page.locator("[data-toast]")).to_have_text("Grid size reset to the default")
    assert grid.evaluate("e => e.style.width + e.style.height") == ""

    # Stage open and closed times: each stroke saves at once and the button ends the mode.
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

    # Stage Day drop-down: the grid changes in place.
    expect(page.locator(".cal2-ev", has_text="Day two briefing")).to_have_count(0)
    day_picker = page.locator("[data-day-select]")
    pick(day_picker, value=second.isoformat())
    expect(page.locator(".cal2-ev", has_text="Day two briefing")).to_be_visible()
    expect(page.locator(".cal2-dtitle")).to_have_count(1)
    expect(day_picker.locator("[data-pl-pop-btn]")).to_have_attribute("aria-expanded", "false")
    pick(day_picker, value="tour")
    # Both tournament days side by side; the smoke matches' day (today) is outside them.
    expect(page.locator(".cal2-dtitle:not(.outside)")).to_have_count(2)

    # Stage phone: the tools fold behind one button, and unfold again on a wide screen.
    page.set_viewport_size({"width": 390, "height": 844})
    select_area = page.locator("[data-select-area]")
    expect(select_area).to_be_hidden()
    expect(page.get_by_label("Help and legend")).to_be_visible()
    page.locator("[data-tools-btn]").click()
    expect(page.locator("[data-tools-btn]")).to_have_attribute("aria-expanded", "true")
    expect(select_area).to_be_visible()
    page.set_viewport_size({"width": 1600, "height": 1000})
    expect(page.locator("[data-tools-btn]")).to_be_hidden()
    assert page.evaluate("window.__noReload") == 1  # nothing above reloaded the page

    # Stage Fields & rooms: the columns fill the width under a full-width card.
    page.goto(reverse("tournament:locations", kwargs={"slug": t.slug}))
    card_box = page.locator(".cal2-filtercard").bounding_box()
    grid_box = page.locator("[data-calendar-host]").bounding_box()
    main = page.locator(".cal2").bounding_box()
    assert abs(card_box["width"] - grid_box["width"]) < 1
    assert abs(grid_box["width"] - main["width"]) < 1
    last = page.locator(".cal2-col").last.bounding_box()
    assert grid_box["x"] + grid_box["width"] - (last["x"] + last["width"]) < 12  # no empty area


def test_the_list_selection_menus_and_pop_ups(host_page, smoke):
    """On one list page: the Publish pop-up sits inside the screen (wide and phone), Reminders
    open as a modal and Remove all asks on top, the public placeholder settings show only for a
    match with an open side, reopening the pop-up after a new selection publishes that one, a
    match is named as the public sees it, and the grid is drawn once on the switch from the list."""
    from core.notifications.models import ReminderRule
    from core.tests.factories import FieldFactory
    from soccer.tests.factories import MatchFactory

    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    t = smoke.tournament
    day = t.start_date
    a, b = item(smoke, "Briefing A", day, 10), item(smoke, "Briefing B", day, 11)
    assert a.is_draft and b.is_draft
    r = item(smoke, "Briefing R", day, 12)
    rule = ReminderRule.objects.create(
        tournament=t, item_key=f"event:{r.pk}", reminders=[{"before": 30}]
    )
    at = dt.datetime.combine(day, dt.time(13), tzinfo=zoneinfo.ZoneInfo(t.timezone))
    field = FieldFactory(tournament=t, name="Final table")
    known = MatchFactory(stage=smoke.stage, field=field, scheduled_start=at)
    open_side = MatchFactory(
        stage=smoke.stage,
        field=field,
        scheduled_start=at + dt.timedelta(hours=1),
        away_team=None,
        away_placeholder="Winner of SF1",
    )
    slot = MatchFactory(  # PB-018: hides its placeholders from the public
        stage=smoke.stage,
        field=FieldFactory(tournament=t, name="Table A"),
        scheduled_start=at + dt.timedelta(hours=2),
        away_team=None,
        away_placeholder=f"Winner of {smoke.league.abbrev}#0:SF1",
        hide_placeholders=True,
    )
    page.goto(f"/t/{t.slug}/calendar/?view=list&day={day.isoformat()}")
    opener = page.locator("[data-pub-open]")
    count = page.locator("[data-sel-count]")
    publish_item = page.get_by_role("menuitem", name="Publish the selected", exact=True)
    popup = page.locator("#cal2-publish")
    keys = [a, b, r, known, open_side, slot]

    def row(obj):
        kind = "match" if obj in (known, open_side, slot) else "event"
        return page.locator(f'[data-item="{kind}:{obj.pk}"] [data-row-select]')

    def only(*chosen):
        for obj in keys:
            row(obj).set_checked(obj in chosen)

    def open_popup():
        opener.click()
        publish_item.click()
        expect(popup).to_be_visible()

    # Stage the Publish pop-up is centred inside the screen, wide and on a phone.
    only(a)
    expect(opener).to_have_text(re.compile(r"Publish\s*1\s*▾"))
    for size in ((1600, 1000), (390, 844)):
        page.set_viewport_size({"width": size[0], "height": size[1]})
        open_popup()
        box = popup.bounding_box()
        assert box["x"] >= 0 and box["y"] >= 0, size
        assert popup.evaluate("e => e.matches(':modal')"), size  # the page behind is inert
        assert box["x"] + box["width"] <= size[0] and box["y"] + box["height"] <= size[1], size
        assert abs((box["x"] + box["width"] / 2) - size[0] / 2) < 2, size  # centred
        expect(popup.locator('[data-pub-notice="now"]')).to_be_in_viewport()
        popup.locator("[data-pub-cancel]").click()
        expect(popup).to_be_hidden()

    # Stage Reminders open as a modal without an empty bullet (still on the phone).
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
    page.set_viewport_size({"width": 1600, "height": 1000})

    # Stage Remove all reminders asks on top of the Reminders dialog.
    only(r)
    page.locator("[data-rem-btn]").click()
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
    dialog.get_by_role("button", name="Close").click()
    expect(dialog).to_be_hidden()

    # Stage the public placeholder settings show only for a match with an open side.
    winner = page.get_by_role("menuitem", name="Public: show 'Winner of …'")
    undecided = page.get_by_role("menuitem", name="Public: show 'Opponent to be decided'")
    only(known)
    opener.click()
    expect(publish_item).to_be_visible()
    expect(winner).to_be_hidden()
    expect(undecided).to_be_hidden()
    page.keyboard.press("Escape")
    row(open_side).check()
    opener.click()
    expect(winner).to_be_visible()
    expect(undecided).to_be_visible()
    page.keyboard.press("Escape")

    # Stage reopening the pop-up after changing the selection publishes the new one only.
    only(a)
    expect(count).to_have_text("1 selected")
    open_popup()
    expect(popup).to_contain_text("Publish 1 item")
    expect(popup).to_contain_text("Briefing A")
    popup.locator("[data-pub-cancel]").click()
    expect(popup).to_be_hidden()
    only(b)
    expect(count).to_have_text("1 selected")
    open_popup()
    expect(popup).to_contain_text("Briefing B")
    expect(popup).not_to_contain_text("Briefing A")
    with page.expect_response(lambda resp: resp.request.method == "POST"):
        popup.locator('[data-pub-notice="none"]').click()
    a.refresh_from_db()
    b.refresh_from_db()
    assert not b.is_draft, "the item in the reopened pop-up is published"
    assert a.is_draft, "the cancelled one is not"

    # Stage PB-018: a match that hides its placeholders is named as the public sees it.
    only(slot)
    open_popup()
    expect(popup).to_contain_text(f"{slot.home_team.name} vs Opponent to be decided")
    expect(popup).not_to_contain_text("Winner SF1")
    popup.locator("[data-pub-cancel]").click()
    expect(popup).to_be_hidden()

    # Stage the grid is drawn once when the list gives way to it, and again for a new width.
    # (The resize observer drew it a second time 300 ms after the switch, though its width had not
    # changed: every card was replaced a moment after it showed.)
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
    now_utc = dt.datetime.now(dt.UTC)
    page.clock.install(time=now_utc)
    page.clock.pause_at(now_utc + dt.timedelta(seconds=1))  # the observer's 300 ms wait: run_for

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
