"""The volunteer to-dos in the browser: a skipped rejection notice with its note on the dashboard,
reached from the applications page."""

import re

from django.urls import reverse
from playwright.sync_api import expect

from core.tests.factories import make_applicant
from tests.browser.picklist import pick
from tests.helpers import make_caller


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def _name(user):
    return user.get_full_name() or user.email


def test_a_skipped_notice_keeps_its_note_and_whom_it_asks_on_the_dashboard(
    host_page, live_server, smoke
):
    page, tournament = host_page, smoke.tournament
    soccer = make_caller("soccer.committee", tournament)
    make_applicant(tournament=tournament, first_name="Dan", last_name="Declined")

    page.goto(live_server.url + _url("applications", tournament))
    row = page.get_by_role("row").filter(has_text="Dan Declined")
    row.get_by_role("button", name="Veto", exact=True).click()
    page.locator('.rcj-dialog [data-rcj="action"]').click()
    expect(page.get_by_role("heading", name="Send the rejection e-mail")).to_be_visible()
    page.get_by_label("Why it waits").fill("Ask the venue first")
    pick(page.locator("#rejection-skip-asked"), _name(soccer))
    page.get_by_role("button", name="Skip for now").click()

    link = page.get_by_role("link", name="Your volunteer to-dos: 1 open")
    expect(link).to_be_visible()
    link.click()

    page.wait_for_url(re.compile(r"\?todo=volunteers&once=1#todo-dashboard$"))
    item = page.locator('[data-todo-key^="volunteers:notices:"]')
    expect(item).to_contain_text("Dan Declined")
    expect(item.locator(".todo-hint")).to_contain_text(
        f"Skipped by {_name(smoke.host)}: Ask the venue first. Asked {_name(soccer)} to look."
    )
