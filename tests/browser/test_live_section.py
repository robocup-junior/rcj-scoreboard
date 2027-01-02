"""The Live section in a browser: the running matches renew by themselves, and a match on the day
line opens enlarged, also where a mark of an outage lies on it."""

import datetime as dt

import pytest
from django.urls import reverse
from django.utils import timezone
from playwright.sync_api import expect

from core.tests.factories import FieldFactory
from soccer.models import LiveEvent, LiveOutage
from soccer.tests.factories import MatchFactory
from soccer.tests.live_page import live
from tests.browser.conftest import assert_no_console_errors, sign_in

pytestmark = [pytest.mark.browser, pytest.mark.django_db(transaction=True)]
SECOND = dt.timedelta(seconds=1)


def test_now_renews_itself_and_a_match_opens_enlarged(
    context, page, live_server, public_tournament, stage, host
):
    field = FieldFactory(tournament=public_tournament, name="Field 2")
    match = MatchFactory(stage=stage, field=field, duration=dt.timedelta(minutes=25))
    began = timezone.now() - 600 * SECOND
    live(match, began_at=began)
    sign_in(context, live_server, host)
    page.goto(live_server.url + reverse("soccer:live_now", args=[public_tournament.slug]))
    link = page.locator("[data-live-now] a", has_text=match.code)
    link.focus()
    live(match, began_at=began, home=5)
    expect(page.locator("[data-live-now]")).to_contain_text("5\N{EN DASH}1")
    expect(link).to_be_focused()

    reading = {"game_stage": "first_half", "game_ms": 0, "running": True, "home": 0, "away": 0}
    LiveEvent.objects.create(
        match=match,
        event_id="00000000-0000-4000-8000-000000000002",
        key="k",
        run="00000000-0000-4000-8000-000000000001",
        seq=1,
        type="clock_start",
        data={},
        at=began,
        lag=dt.timedelta(),
        received_at=began,
        **reading,
    )
    # A long one in the middle of the match, where a click lands, and a short gap.
    for ago, silent in ((400, 200), (60, 6)):
        LiveOutage.objects.create(
            match=match,
            field=field,
            source="phone",
            key="k",
            next_key="k",
            began_at=timezone.now() - ago * SECOND,
            ended_at=timezone.now() - (ago - silent) * SECOND,
        )
    page.get_by_role("link", name="Outages", exact=True).click()
    table = page.get_by_role("table", name="Outages")
    expect(table.locator("tbody tr")).to_have_count(1)
    page.locator(".live-track > a").click()
    gaps = page.get_by_role("table", name="Gaps of this match")
    expect(gaps.locator("tbody tr")).to_have_count(2)
    expect(gaps).to_contain_text("short gap")
    expect(table.locator("tbody tr")).to_have_count(1)
    assert_no_console_errors(page)
