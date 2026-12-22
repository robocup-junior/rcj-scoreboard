"""The volunteer application as cards (#590): the days and times of "When you can help", the
error summary after a failed send, and the notice when the referee card appears."""

import datetime

import pytest
from django.conf import settings
from django.test import Client
from playwright.sync_api import expect

from core.models import Person
from core.people.availability import day_picks
from core.tests.factories import RoleFactory, UserFactory


@pytest.fixture
def applicant_page(page, context, live_server, smoke):
    """``page`` signed in as an applicant, on the open volunteer form of the smoke tournament."""
    tournament = smoke.tournament
    tournament.is_public = True
    tournament.accept_volunteer_requests = True
    tournament.save()
    tournament.default_roles.clear()
    RoleFactory(tournament=tournament, league=None, name="Runner")
    user = UserFactory(first_name="Grace", last_name="Hopper")
    client = Client()
    client.force_login(user)
    context.add_cookies(
        [
            {
                "name": settings.SESSION_COOKIE_NAME,
                "value": client.cookies[settings.SESSION_COOKIE_NAME].value,
                "url": live_server.url,
            }
        ]
    )
    page.goto(f"/t/{tournament.slug}/volunteer/")
    page.user = user
    return page


def _day(page, n):
    return page.locator("[data-avail-day]").nth(n)


def test_a_day_shows_its_choice_only_when_ticked_and_its_times_only_for_from_to(applicant_page):
    page = applicant_page
    day = _day(page, 0)
    choice = day.locator("[data-avail-span]")
    times = day.locator("[data-avail-times-box]")
    expect(choice).to_be_hidden()
    expect(times).to_be_hidden()
    day.get_by_role("checkbox").check()
    expect(choice).to_be_visible()
    expect(day.locator("[data-avail-whole]")).to_be_checked()
    expect(times).to_be_hidden()
    day.locator("[data-avail-from-to]").check()
    expect(times).to_be_visible()
    expect(day.locator('input[type="time"]').first).to_be_focused()
    day.get_by_role("checkbox").uncheck()
    expect(choice).to_be_hidden()
    expect(times).to_be_hidden()


def test_a_whole_day_and_a_window_are_saved(applicant_page, smoke):
    page = applicant_page
    page.get_by_role("button", name="Add Runner", exact=True).click()
    first, second = _day(page, 0), _day(page, 1)
    first.get_by_role("checkbox").check()  # Whole day, the default
    second.get_by_role("checkbox").check()
    second.locator("[data-avail-from-to]").check()
    second.locator('input[type="time"]').nth(0).fill("10:00")
    second.locator('input[type="time"]').nth(1).fill("12:30")
    page.get_by_label("I have read this privacy notice", exact=True).check()
    page.get_by_role("button", name="Send request", exact=True).click()
    expect(page.get_by_text("pending", exact=True)).to_be_visible()
    person = Person.objects.get(user=page.user)
    start = smoke.tournament.start_date
    picks = day_picks(person)
    assert picks[start] is None
    assert picks[start + datetime.timedelta(days=1)] == (datetime.time(10), datetime.time(12, 30))


def test_a_failed_send_lists_the_referee_card_error_in_a_summary_it_focuses(applicant_page):
    page = applicant_page
    page.get_by_role("button", name="Add Soccer: Referee").click()
    expect(page.locator("#referee-card")).to_be_visible()
    page.get_by_role("button", name="Send request", exact=True).click()
    summary = page.locator("[data-error-summary]")
    expect(summary).to_be_focused()
    expect(summary).to_contain_text("Not sent")
    expect(summary.get_by_role("link", name="Leagues you can referee")).to_be_visible()
    expect(summary).to_contain_text("Pick at least one league")


def test_the_referee_card_announces_itself_under_the_wishes(applicant_page):
    page = applicant_page
    notice = page.locator("[data-card-notices]")
    expect(notice).to_have_text("")
    page.get_by_role("button", name="Add Soccer: Referee").click()
    expect(notice).to_contain_text("Referee questions added below.")
    notice.get_by_role("link", name="Go to them").click()
    expect(page.locator("#referee-card-title")).to_be_focused()
    page.get_by_role("button", name="Remove Soccer: Referee").click()
    expect(notice).to_have_text("")
