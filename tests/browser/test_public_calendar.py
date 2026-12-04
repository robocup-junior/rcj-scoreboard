"""#178: the read-only calendar on the public dashboard opens a pop-up and changes nothing."""

import datetime
import re
import zoneinfo

from django.urls import reverse
from playwright.sync_api import expect

from core.fields.locations import room
from core.models import TeamEvent
from core.publish.state import set_published
from tests.browser.picklist import pick


def test_a_visitor_opens_an_item_s_pop_up_and_nothing_moves(page, smoke):
    t = smoke.tournament
    t.is_public = True
    t.save()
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

    page.goto(reverse("tournament:dashboard", kwargs={"slug": t.slug}))
    url = page.url
    pick(page.locator("[data-day-select]"), value="tour")
    page.click('[data-view-btn="list"]')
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


def test_a_team_sees_its_cancelled_match_marked_on_the_grid(page, context, live_server, smoke):
    from django.conf import settings
    from django.test import Client

    from documents.tests.factories import team_contact
    from soccer.models import Match
    from soccer.tests.factories import report_match

    t = smoke.tournament
    match = smoke.matches[0]
    start = datetime.datetime.combine(
        t.start_date, datetime.time(10), tzinfo=zoneinfo.ZoneInfo(t.timezone)
    )
    report_match(match, status=Match.Status.CANCELLED, scheduled_start=start)
    client = Client()
    client.force_login(team_contact(match.home_team))
    cookie = client.cookies[settings.SESSION_COOKIE_NAME].value
    context.add_cookies(
        [{"name": settings.SESSION_COOKIE_NAME, "value": cookie, "url": live_server.url}]
    )

    page.goto(reverse("portal:home", kwargs={"slug": t.slug, "team_pk": match.home_team.pk}))
    pick(page.locator("[data-day-select]"), value="tour")
    card = page.locator("#cal-app .cal2-m.cancelled")
    expect(card).to_contain_text("Cancelled")
    assert "(cancelled)" in card.get_attribute("aria-label")


def test_the_team_finder_only_fills_the_field_and_the_button_opens_the_team(page, smoke):
    from core.tests.factories import TeamFactory

    t = smoke.tournament
    t.is_public = True
    t.save()
    team = TeamFactory(league=smoke.league, name="Finder Foxes")
    url = reverse("tournament:dashboard", kwargs={"slug": t.slug})
    page.goto(url)
    finder = page.locator("[data-team-finder]")
    expect(finder.locator("[data-pl-pop-btn]")).to_have_text("Choose a team")
    pick(finder, value=str(team.pk))
    expect(finder.locator("[data-pl-pop-btn]")).to_contain_text("Finder Foxes")
    assert page.url.endswith(url)  # picking did not navigate
    finder.locator(".team-finder-go").click()
    expect(page).to_have_url(re.compile(rf"/teams/{team.pk}/schedule/"))
