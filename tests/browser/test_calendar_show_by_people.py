"""Show by People (#553): a person's column draws the real items. Two at one time sit side by
side; selecting a card selects its match, which the selection bar then unplaces; the Leagues
pick list still filters the list, which is loaded when it is switched to."""

import datetime as dt
import zoneinfo

import pytest
from playwright.sync_api import expect

from core.tests.factories import FieldFactory, LeagueFactory
from soccer.models import Match
from soccer.tests.factories import MatchFactory, MatchRefereeFactory
from soccer.tests.scheduling_helpers import eligible_referee


def at(tournament, hour):
    return dt.datetime.combine(
        tournament.start_date, dt.time(hour), tzinfo=zoneinfo.ZoneInfo(tournament.timezone)
    )


@pytest.mark.console_errors_ok(
    "unplacing a refereed match asks first: the question is a 409 answer"
)
def test_a_person_column_shows_double_bookings_and_acts_on_the_real_items(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    t = smoke.tournament
    other = LeagueFactory(tournament=t, abbrev="OTH", name="Other League")
    rita = eligible_referee(smoke.league, person__first_name="Rita", person__last_name="Ref")
    a, b = (
        MatchFactory(
            stage=smoke.stage,
            field=FieldFactory(tournament=t, name=f"Table {n}"),
            scheduled_start=at(t, 10),
            duration=dt.timedelta(minutes=30),
        )
        for n in (7, 8)
    )
    for match in (a, b):
        MatchRefereeFactory(match=match, referee=rita)

    page.goto(f"/t/{t.slug}/calendar/?by=people&day={t.start_date.isoformat()}")

    # Both of Rita's 10:00 matches are visible, side by side in her column.
    card_a = page.locator(f'.cal2-m[data-key="match:{a.pk}"]').first
    card_b = page.locator(f'.cal2-m[data-key="match:{b.pk}"]').first
    expect(card_a).to_be_visible()
    expect(card_b).to_be_visible()
    box_a, box_b = card_a.bounding_box(), card_b.bounding_box()
    assert (
        box_a["x"] + box_a["width"] <= box_b["x"] + 1
        or box_b["x"] + box_b["width"] <= box_a["x"] + 1
    )

    # Selecting a card selects the match itself: Unplace takes it off the calendar.
    card_a.click()
    expect(page.locator("[data-sel-count]")).to_have_text("1 selected")
    unplace = page.locator("[data-unplace-btn]")
    expect(unplace).to_be_enabled()
    unplace.click()
    action = page.locator('.rcj-dialog [data-rcj="action"]')
    action.click()  # it has a referee: the one dialog asks before removing them
    expect(page.locator(f'[data-key="match:{a.pk}"]')).to_have_count(0)
    a.refresh_from_db()
    assert a.scheduled_start is None or a.field_id is None or a.status != Match.Status.SCHEDULED

    # The list is loaded when it is switched to, with the edit made on the grid. When that fails,
    # it says so and can be tried again.
    rows = page.locator("[data-list-host] [data-item]")
    expect(rows).to_have_count(0)
    page.route("**/calendar/data/**", lambda route: route.abort())
    page.locator('[data-view-btn="list"]').click()
    expect(page.locator("[data-list-host]")).to_contain_text("The list could not be loaded.")
    page.unroute("**/calendar/data/**")
    page.get_by_role("button", name="Try again").click()
    row = page.locator(f'[data-item="match:{b.pk}"]')
    expect(row).to_be_visible()
    expect(page.locator(f'[data-item="match:{a.pk}"]')).to_have_count(0)

    # There, the Leagues pick list still hides the rows.
    page.locator("[data-league-summary]").click()
    page.locator(f'#cal2-leagues input[value="{other.pk}"]').check()
    page.locator("[data-league-others]").check()  # the Smoke League is hidden
    expect(row).to_be_hidden()
