"""The volunteer application as cards (#590): the days and times of "When you can help", the
error summary after a failed send, and the notice when the referee card appears."""

import datetime

import pytest
from playwright.sync_api import expect

from core.models import Person
from core.people.availability import day_picks
from core.tests.factories import RoleFactory, UserFactory
from core.tests.volunteer_form_helpers import with_profile
from tests.browser.conftest import sign_in
from tests.browser.picklist import pick


@pytest.fixture
def applicant_page(page, context, live_server, smoke):
    """``page`` signed in as an applicant, on the open volunteer form of the smoke tournament."""
    tournament = smoke.tournament
    tournament.is_public = True
    tournament.accept_volunteer_requests = True
    tournament.save()
    tournament.default_roles.clear()
    RoleFactory(tournament=tournament, league=None, name="Runner")
    user = with_profile(UserFactory(first_name="Grace", last_name="Hopper"))
    sign_in(context, live_server, user)
    page.goto(f"/t/{tournament.slug}/volunteer/")
    leagues = page.locator("#id_preferred_groups")
    pick(leagues, "Smoke League")  # the roles below follow the leagues
    pick(leagues, "General Volunteers")
    page.keyboard.press("Escape")
    page.user = user
    return page


def _day(page, n):
    return page.locator("[data-avail-day]").nth(n)


def test_the_referee_card_follows_the_wish_a_failed_send_lists_its_error_and_days_are_saved(
    applicant_page, smoke
):
    page = applicant_page
    card = page.locator("[data-referee-card]")
    notice = page.locator("[data-card-notices]")
    # Stage 1: the card shows only while the referee wish is picked, and says so under the wishes.
    expect(notice).to_have_text("")
    expect(card).to_be_hidden()
    page.get_by_role("button", name="Add Soccer: Referee").click()
    expect(card).to_be_visible()
    expect(card.get_by_text("Leagues you can referee", exact=True)).to_be_visible()
    expect(notice).to_contain_text("Referee questions added below.")
    notice.get_by_role("link", name="Go to them").click()
    expect(page.locator("#referee-card-title")).to_be_focused()

    # Stage 2: a failed send lists the referee card's error in a summary it focuses.
    page.get_by_role("button", name="Send application", exact=True).click()
    summary = page.locator("[data-error-summary]")
    expect(summary).to_be_focused()
    expect(summary).to_contain_text("Not sent")
    expect(summary.get_by_role("link", name="Leagues you can referee")).to_be_visible()
    expect(summary).to_contain_text("Pick at least one league")
    page.get_by_role("button", name="Remove Soccer: Referee").click()
    expect(card).to_be_hidden()
    expect(notice).to_have_text("")

    # Stage 3: a day shows its choice only when ticked and its times only for from-to.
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
    day.get_by_role("checkbox").uncheck()  # unticking the day hides its choice and times again
    expect(choice).to_be_hidden()
    expect(times).to_be_hidden()
    day.get_by_role("checkbox").check()
    day.locator("[data-avail-from-to]").check()
    expect(times).to_be_visible()

    # The team's name is asked only of someone who travels with one.
    team = page.get_by_label("Team name", exact=True)
    expect(team).to_be_hidden()
    page.get_by_label("I am travelling with a competing team", exact=True).check()
    team.fill("RoboOtters")

    # Stage 4: a whole day and a window are saved.
    day.locator("[data-avail-whole]").check()
    second = _day(page, 1)
    second.get_by_role("checkbox").check()
    second.locator("[data-avail-from-to]").check()
    second.locator('input[type="time"]').nth(0).fill("10:00")
    second.locator('input[type="time"]').nth(1).fill("12:30")
    page.get_by_role("button", name="Add Runner", exact=True).click()
    page.locator('[name="motivation"]').fill("To give something back.")
    page.get_by_label("I have read and accept the privacy notice", exact=True).check()
    page.get_by_role("button", name="Send application", exact=True).click()
    expect(page.locator("[data-waiting]")).to_be_visible()
    person = Person.objects.get(user=page.user)
    start = smoke.tournament.start_date
    picks = day_picks(person)
    assert person.team_name == "RoboOtters"
    assert picks[start] is None
    assert picks[start + datetime.timedelta(days=1)] == (datetime.time(10), datetime.time(12, 30))


def test_switching_the_language_asks_before_it_drops_what_was_entered(applicant_page):
    page = applicant_page
    note = page.locator('[name="application_note"]')
    menu = page.locator(".language-menu")
    answers, asked = [False, True], []

    def answer(dialog):
        asked.append(dialog.message)
        if answers.pop(0):
            dialog.accept()
        else:
            dialog.dismiss()

    page.on("dialog", answer)
    note.fill("I bring a whistle.")
    menu.locator("summary").click()
    menu.get_by_role("button", name="Deutsch (Du)").click()
    expect(note).to_have_value("I bring a whistle.")
    expect(page.locator("html")).to_have_attribute("lang", "en")

    if not menu.get_by_role("button", name="Deutsch (Du)").is_visible():
        menu.locator("summary").click()
    menu.get_by_role("button", name="Deutsch (Du)").click()
    expect(page.locator("html")).to_have_attribute("lang", "de")

    # Nothing entered: no question.
    menu.locator("summary").click()
    menu.get_by_role("button", name="English").click()
    expect(page.locator("html")).to_have_attribute("lang", "en")
    assert len(asked) == 2
