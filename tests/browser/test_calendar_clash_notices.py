"""The clash notice above the Calendar and a stage's Fixtures page follows the calendar's writes:
taking the clashing match off the calendar takes the notice away, and a clash that comes back
brings it back, with no reload of the page."""

import datetime as dt

import pytest
from playwright.sync_api import expect

from core.tests.factories import FieldFactory
from soccer.models import Match
from soccer.tests.factories import MatchFactory


@pytest.fixture
def clash(smoke):
    """The first match's home team plays again 5 minutes after that match starts, on another
    table: a clash whatever the match length (in two places at once, or short of its rest)."""
    first = smoke.matches[0]
    return MatchFactory(
        stage=smoke.stage,
        field=FieldFactory(tournament=smoke.tournament),
        home_team=first.home_team,
        scheduled_start=first.scheduled_start + dt.timedelta(minutes=5),
        visibility="internal",
    )


def _unplace_and_back(page, clash):
    start, field = clash.scheduled_start, clash.field
    notices = page.locator("[data-clash-host] [data-clash-notice]")
    expect(notices).to_have_count(1)
    page.wait_for_function(
        "(id) => window.RCJCalendar && RCJCalendar.data().matches.some((m) => m.id === id)",
        arg=clash.pk,
    )
    page.evaluate(
        "(id) => RCJCalendar.unplace(RCJCalendar.data().matches.find((m) => m.id === id))",
        clash.pk,
    )
    expect(notices).to_have_count(0)

    # Someone puts it back (another tab): the next refresh shows the notice again.
    clash.refresh_from_db()
    clash.scheduled_start, clash.field = start, field
    clash.save()
    page.evaluate("RCJCalendar.reload()")
    expect(notices).to_have_count(1)


@pytest.mark.ledger("NB-29")
def test_the_notices_follow_a_write_without_a_reload_and_a_stale_write_says_what_happened(
    host_page, smoke, clash
):
    """The calendar's and the Fixtures page's clash notice follow a write. RA-S1: a stale
    calendar write tells the person what happened (the server's sentence), not "That did not
    work.", and the page catches up."""
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/calendar/")
    _unplace_and_back(page, clash)

    # Stage RA-S1: another editor's save moves the version on; the page explains and re-reads.
    page.wait_for_function("window.RCJCalendar && RCJCalendar.data().matches.length > 0")
    first = page.evaluate("RCJCalendar.data().matches[0].id")
    other = Match.objects.get(pk=first)
    other.duration = other.duration + dt.timedelta(minutes=1)
    other.save()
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

    # Stage: the Fixtures page notice follows a write too (the calendar write put the clash back).
    clash.refresh_from_db()
    page.goto(f"/t/{smoke.tournament.slug}/leagues/SMK/stages/{smoke.stage.pk}/schedule/")
    page.wait_for_url(f"**/stages/{smoke.stage.pk}/**")
    _unplace_and_back(page, clash)
