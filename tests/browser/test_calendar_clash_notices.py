"""The clash notice above the Calendar and a stage's Fixtures page follows the calendar's writes:
taking the clashing match off the calendar takes the notice away, and a clash that comes back
brings it back, with no reload of the page."""

import datetime as dt

import pytest
from playwright.sync_api import expect

from core.tests.factories import FieldFactory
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


def test_the_calendar_notice_follows_a_write_without_a_reload(host_page, smoke, clash):
    host_page.goto(f"/t/{smoke.tournament.slug}/calendar/")
    _unplace_and_back(host_page, clash)


def test_the_fixtures_page_notice_follows_a_write_without_a_reload(host_page, smoke, clash):
    host_page.goto(f"/t/{smoke.tournament.slug}/leagues/SMK/stages/{smoke.stage.pk}/schedule/")
    host_page.wait_for_url(f"**/stages/{smoke.stage.pk}/**")
    _unplace_and_back(host_page, clash)
