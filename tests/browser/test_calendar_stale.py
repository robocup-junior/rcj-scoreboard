"""RA-S1: a stale calendar write tells the person what happened (the server's sentence), not
"That did not work.", and the page catches up."""

import datetime

import pytest
from playwright.sync_api import expect

from soccer.models import Match

pytestmark = pytest.mark.ledger("NB-29")


def test_a_stale_unplace_shows_who_changed_it_and_reloads_the_data(host_page, smoke):
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/calendar/")
    page.wait_for_function("window.RCJCalendar && RCJCalendar.data().matches.length > 0")
    first = page.evaluate("RCJCalendar.data().matches[0].id")
    other = Match.objects.get(pk=first)
    other.duration = other.duration + datetime.timedelta(minutes=1)
    other.save()  # another editor's save moves the version on
    page.evaluate("RCJCalendar.unplace(RCJCalendar.data().matches[0])")
    toast = page.locator("[data-toast]")
    expect(toast).to_contain_text("Nothing was saved")
    expect(toast).not_to_contain_text("That did not work")
    # the page re-read the data: the same call now carries the new token and is not stale
    page.wait_for_function(
        "(id) => RCJCalendar.data().matches.concat(RCJCalendar.data().unplaced || []).some((m) => m.id === id && m.version >= 1)",
        arg=first,
    )
    assert page.console_errors == [
        "Failed to load resource: the server responded with a status of 409 (Conflict)"
    ]
    page.console_errors.clear()
