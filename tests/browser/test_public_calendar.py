"""#178: the read-only calendar on the public dashboard opens a pop-up and changes nothing."""

import datetime
import re
import zoneinfo

from django.urls import reverse
from playwright.sync_api import expect

from core.fields.locations import room
from core.models import TeamEvent
from core.publish.state import set_published
from core.tests.factories import TeamFactory
from tests.browser.conftest import sign_in
from tests.browser.picklist import pick


def test_a_visitor_opens_an_item_s_pop_up_nothing_moves_and_the_team_finder_opens_a_team(
    page, smoke
):
    t = smoke.tournament
    t.is_public = True
    t.save()
    # Stage: an empty calendar names the schedule (#951): standings may be public all the same.
    for match in smoke.matches:
        match.visibility = "internal"
        match.save(update_fields=["visibility"])
    page.goto(reverse("tournament:dashboard", kwargs={"slug": t.slug}))
    note = page.locator("[data-ro-note]")
    expect(note).to_have_text("No schedule is published yet.")
    start = datetime.datetime.combine(
        t.start_date, datetime.time(10), tzinfo=zoneinfo.ZoneInfo(t.timezone)
    )
    item = TeamEvent.objects.create(
        tournament=t,
        name="Opening ceremony",
        starts_at=start,
        ends_at=start + datetime.timedelta(minutes=30),
        public=True,
    )
    item.fields.set([room(t, "Main hall")])
    set_published([item], "publish")
    team = TeamFactory(league=smoke.league, name="Finder Foxes")

    page.goto(reverse("tournament:dashboard", kwargs={"slug": t.slug}))
    expect(note).to_be_hidden()
    url = page.url
    pick(page.locator("[data-day-select]"), value="tour")
    # The list is loaded when it is switched to; when that fails, the keyboard can try again.
    page.route(re.compile("view=list"), lambda r: r.fulfill(content_type="text/html", body="Busy"))
    page.click('[data-view-btn="list"]')
    expect(page.locator("[data-list-host]")).to_contain_text("The list could not be loaded.")
    page.unroute(re.compile("view=list"))
    page.get_by_role("button", name="Try again").press("Enter")
    row = page.locator("[data-list-host] [data-item]", has_text="Opening ceremony")
    row.click()
    dialog = page.locator(".rcj-dialog")
    expect(dialog).to_contain_text("Opening ceremony")
    expect(dialog).to_contain_text("Main hall")
    expect(dialog).to_contain_text("For everyone")
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(row).to_be_focused()

    page.click('[data-view-btn="calendar"]')
    card = page.locator("#cal-app .cal2-card", has_text="Opening ceremony")
    card.focus()
    page.keyboard.press("Enter")
    expect(dialog).to_contain_text("Opening ceremony")
    assert page.locator("#cal-app [draggable=true]").count() == 0
    assert page.url == url

    # Stage: the team finder only fills the field, and the button opens the team.
    finder = page.locator("[data-team-finder]")
    expect(finder.locator("[data-pl-pop-btn]")).to_have_text("Choose a team")
    pick(finder, value=str(team.pk))
    expect(finder.locator("[data-pl-pop-btn]")).to_contain_text("Finder Foxes")
    assert page.url.endswith(url)  # picking did not navigate
    finder.locator(".team-finder-go").click()
    expect(page).to_have_url(re.compile(rf"/teams/{team.pk}/schedule/"))


def test_a_team_sees_its_cancelled_match_marked_on_the_grid(page, context, live_server, smoke):
    from documents.tests.factories import team_contact
    from soccer.models import Match
    from soccer.tests.factories import report_match

    t = smoke.tournament
    match = smoke.matches[0]
    start = datetime.datetime.combine(
        t.start_date, datetime.time(10), tzinfo=zoneinfo.ZoneInfo(t.timezone)
    )
    report_match(match, status=Match.Status.CANCELLED, scheduled_start=start)
    sign_in(context, live_server, team_contact(match.home_team))

    page.goto(reverse("portal:home", kwargs={"slug": t.slug, "team_pk": match.home_team.pk}))
    pick(page.locator("[data-day-select]"), value="tour")
    card = page.locator("#cal-app .cal2-m.cancelled")
    expect(card).to_contain_text("Cancelled")
    assert "(cancelled)" in card.get_attribute("aria-label")
