"""Played matches without a time wait at the top of the calendar's tray, under their own heading;
collapsed, the heading opens again when the matches under it change. The matches still to schedule
below them get a heading of their own, and the stage page does not count the played ones as still
to schedule."""

from playwright.sync_api import expect

from soccer.tests.factories import report_match


def test_the_played_heading_opens_again_when_its_matches_change(host_page, smoke):
    first, second = smoke.matches[0], smoke.matches[1]
    report_match(first, 1, 0, scheduled_start=None, field=None)
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/calendar/")
    page.wait_for_function("window.RCJCalendar && RCJCalendar.data().unplaced.length > 0")
    box = page.locator("[data-tray-played]")
    expect(box).to_be_visible()
    expect(box.locator("summary")).to_have_text("Played matches without a time or field")
    expect(box.locator("li")).to_have_count(1)
    expect(box.locator("li")).to_contain_text(first.code)
    # Draggable back onto the calendar, like the other matches in the tray.
    expect(box.locator("li")).to_have_attribute("draggable", "true")

    box.locator("summary").click()
    expect(box).to_have_js_property("open", False)
    page.evaluate("RCJCalendar.reload()")  # the same matches: it stays collapsed
    expect(box).to_have_js_property("open", False)

    report_match(second, 2, 0, scheduled_start=None, field=None)
    page.evaluate("RCJCalendar.reload()")
    expect(box.locator("li")).to_have_count(2)
    expect(box).to_have_js_property("open", True)


def test_matches_still_to_schedule_get_their_own_heading_under_the_played_ones(host_page, smoke):
    played, waiting = smoke.matches[0], smoke.matches[1]
    page = host_page
    rest_head = page.locator("[data-tray-rest-head]")
    waiting.scheduled_start = None
    waiting.save()
    page.goto(f"/t/{smoke.tournament.slug}/calendar/")
    page.wait_for_function("window.RCJCalendar && RCJCalendar.data().unplaced.length > 0")
    # Only matches to schedule: no played section, so no heading over them either.
    expect(page.locator("[data-tray-played]")).to_be_hidden()
    expect(rest_head).to_be_hidden()

    report_match(played, 1, 0, scheduled_start=None, field=None)
    page.evaluate("RCJCalendar.reload()")
    expect(rest_head).to_be_visible()
    expect(rest_head).to_have_text("Still to schedule")
    expect(page.locator("[data-tray-list] li")).to_contain_text(waiting.code)


def test_the_stage_page_does_not_count_a_played_match_without_a_time_as_still_to_schedule(
    host_page, smoke
):
    _placed, waiting, played = smoke.matches
    waiting.scheduled_start = None
    waiting.save()
    report_match(played, 1, 0, scheduled_start=None, field=None)
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/leagues/SMK/stages/{smoke.stage.pk}/schedule/")
    # The schedule step counts the placed match and the one waiting, not the played one.
    expect(page.locator(".fx2-step:nth-child(3) .fx2-st")).to_have_text("1 of 2 scheduled")


def test_a_stage_with_only_played_matches_without_a_time_has_nothing_to_schedule(host_page, smoke):
    for match in smoke.matches:
        report_match(match, 1, 0, scheduled_start=None, field=None)
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/leagues/SMK/stages/{smoke.stage.pk}/schedule/")
    expect(page.locator(".fx2-step:nth-child(3) .fx2-st")).to_have_text("Nothing to schedule")
