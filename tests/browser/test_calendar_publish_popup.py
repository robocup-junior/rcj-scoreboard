"""The calendar's publish pop-up (MAIL-C a): a modal listing what it publishes; cancelling,
changing the selection and opening it again publishes the new selection only. A ``?publish=``
link opens the pop-up, also for a cancelled item."""

import datetime as dt
import time
import zoneinfo

from django.urls import reverse
from playwright.sync_api import expect

from core.fields.locations import room
from core.models import TeamEvent
from core.team_events.writes import publish_events, set_cancelled


def item(smoke, name, hour):
    t = smoke.tournament
    start = dt.datetime.combine(t.start_date, dt.time(hour), tzinfo=zoneinfo.ZoneInfo(t.timezone))
    ev = TeamEvent.objects.create(
        tournament=t, name=name, starts_at=start, ends_at=start + dt.timedelta(minutes=30)
    )
    ev.fields.set([room(t, "Main hall")])
    ev.leagues.set([smoke.league])
    return ev


def calendar(smoke, **query):
    base = reverse("tournament:calendar", kwargs={"slug": smoke.tournament.slug})
    return base + "?" + "&".join(f"{k}={v}" for k, v in query.items())


def test_reopening_the_popup_after_changing_the_selection_publishes_the_new_one(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    a, b = item(smoke, "Briefing A", 10), item(smoke, "Briefing B", 11)
    assert a.is_draft and b.is_draft
    page.goto(calendar(smoke, view="list", day=smoke.tournament.start_date.isoformat()))

    def box(ev):
        return page.locator(f'[data-item="event:{ev.pk}"] [data-row-select]')

    box(a).check()
    expect(page.locator("[data-sel-count]")).to_have_text("1 selected")
    page.locator("[data-pub-open]").click()
    page.get_by_role("menuitem", name="Publish the selected", exact=True).click()
    popup = page.locator("#cal2-publish")
    expect(popup).to_be_visible()
    expect(popup).to_contain_text("Publish 1 item")
    expect(popup).to_contain_text("Briefing A")

    # Cancel, pick B instead, open the pop-up again: it lists B, and confirming publishes only B.
    popup.locator("[data-pub-cancel]").click()
    expect(popup).to_be_hidden()
    box(a).uncheck()
    box(b).check()
    expect(page.locator("[data-sel-count]")).to_have_text("1 selected")
    page.locator("[data-pub-open]").click()
    page.get_by_role("menuitem", name="Publish the selected", exact=True).click()
    expect(popup).to_contain_text("Briefing B")
    expect(popup).not_to_contain_text("Briefing A")
    popup.locator('[data-pub-notice="none"]').click()

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and TeamEvent.objects.get(pk=b.pk).is_draft:
        page.wait_for_timeout(200)
    a.refresh_from_db()
    b.refresh_from_db()
    assert not b.is_draft, "the item in the reopened pop-up is published"
    assert a.is_draft, "the cancelled one is not"


def test_a_publish_link_opens_the_popup_for_a_cancelled_item(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    ev = item(smoke, "Cancelled walk", 10)
    publish_events(smoke.tournament, [ev])
    set_cancelled(smoke.tournament, ev, cancelled=True)
    page.goto(
        calendar(smoke, publish=f"event:{ev.pk}", day=smoke.tournament.start_date.isoformat())
    )
    popup = page.locator("#cal2-publish")
    expect(popup).to_be_visible()
    expect(popup).to_contain_text("Cancelled walk")


def test_the_item_page_publishes_one_item_in_the_popup_and_takes_it_back(host_page, smoke):
    """PB-038: Publish on the calendar item page opens the 'Publish 1 item' pop-up; once
    published, Unpublish asks in the shared dialog and makes it not published again."""
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    ev = item(smoke, "Walk-in", 10)
    edit = reverse(
        "tournament:team_event_edit", kwargs={"slug": smoke.tournament.slug, "pk": ev.pk}
    )
    page.goto(edit)
    expect(page.locator("[data-state-badge]")).to_have_text("Not published")
    expect(page.locator("[data-item-take-back]")).to_be_hidden()
    page.locator("[data-item-publish]").click()
    popup = page.locator("#cal2-publish")
    expect(popup).to_be_visible()
    expect(popup.locator("[data-pub-title]")).to_have_text("Publish 1 item")
    popup.locator('[data-pub-notice="none"]').click()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and TeamEvent.objects.get(pk=ev.pk).is_draft:
        page.wait_for_timeout(200)
    assert not TeamEvent.objects.get(pk=ev.pk).is_draft

    page.goto(edit)
    page.wait_for_function("window.rcj && rcj.dialog")
    expect(page.locator("[data-state-badge]")).to_have_text("Published")
    page.locator("[data-item-take-back]").click()
    dialog = page.locator(".rcj-dialog")
    expect(dialog).to_contain_text("Unpublish Walk-in?")
    dialog.locator('[data-rcj="action"]').click()
    expect(page.locator("[data-state-badge]")).to_have_text("Not published")
    assert TeamEvent.objects.get(pk=ev.pk).is_draft


def test_an_item_without_a_location_warns_and_is_published_without_location(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    ev = item(smoke, "Opening", 10)
    ev.fields.clear()
    page.goto(
        calendar(smoke, publish=f"event:{ev.pk}", day=smoke.tournament.start_date.isoformat())
    )
    # PB-01: a warning in the shared dialog, not a refusal; the pop-up follows.
    warning = page.locator(".rcj-dialog")
    expect(warning).to_contain_text("Opening does not have a location set.")
    warning.get_by_role("button", name="Publish without location").click()
    popup = page.locator("#cal2-publish")
    expect(popup).to_be_visible()
    expect(popup).to_contain_text("Opening")
    popup.locator('[data-pub-notice="none"]').click()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and TeamEvent.objects.get(pk=ev.pk).is_draft:
        page.wait_for_timeout(200)
    assert not TeamEvent.objects.get(pk=ev.pk).is_draft


def test_the_popup_names_a_match_as_the_public_will_see_it(host_page, smoke):
    """PB-018: a match that hides its placeholders is listed in the publish pop-up with the
    matchup teams and the public will see ("Opponent to be decided"), not the staff one."""
    from core.tests.factories import FieldFactory
    from soccer.tests.factories import MatchFactory

    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    t = smoke.tournament
    start = dt.datetime.combine(t.start_date, dt.time(9), tzinfo=zoneinfo.ZoneInfo(t.timezone))
    slot = MatchFactory(
        stage=smoke.stage,
        field=FieldFactory(tournament=t, name="Table A"),
        scheduled_start=start,
        away_team=None,
        away_placeholder=f"Winner of {smoke.league.abbrev}#0:SF1",
        hide_placeholders=True,
    )
    page.goto(calendar(smoke, view="list", day=t.start_date.isoformat()))
    page.locator(f'[data-item="match:{slot.pk}"] [data-row-select]').check()
    page.locator("[data-pub-open]").click()
    page.get_by_role("menuitem", name="Publish the selected", exact=True).click()
    popup = page.locator("#cal2-publish")
    expect(popup).to_be_visible()
    expect(popup).to_contain_text(f"{slot.home_team.name} vs Opponent to be decided")
    expect(popup).not_to_contain_text("Winner SF1")
