"""Reviewing what waits for Publish (CA-031, PB-031, PB-033, PB-034, PB-024): the bar's "Review on
the calendar" switches on the published chips and opens the calendar with the waiting items
selected, blinking and in view; the chips filter the grid and the list; Publish sits beside
Select all and is there without a selection."""

import datetime as dt
import re
import zoneinfo

from django.urls import reverse
from playwright.sync_api import expect

from core.fields.locations import room
from core.models import TeamEvent
from core.team_events.writes import publish_events


def item(smoke, name, day, hour, minute=0):
    t = smoke.tournament
    start = dt.datetime.combine(day, dt.time(hour, minute), tzinfo=zoneinfo.ZoneInfo(t.timezone))
    ev = TeamEvent.objects.create(
        tournament=t, name=name, starts_at=start, ends_at=start + dt.timedelta(minutes=20)
    )
    ev.fields.set([room(t, "Main hall")])
    ev.leagues.set([smoke.league])
    return ev


def changed_match(smoke, day, hour):
    """A published match whose working values differ from what was published."""
    m = smoke.matches[0]
    start = dt.datetime.combine(
        day, dt.time(hour), tzinfo=zoneinfo.ZoneInfo(smoke.tournament.timezone)
    )
    m.scheduled_start, m.published_snapshot = start, {"start": None}
    m.save()
    return m


def calendar(smoke, **query):
    base = reverse("tournament:calendar", kwargs={"slug": smoke.tournament.slug})
    return base + ("?" + "&".join(f"{k}={v}" for k, v in query.items()) if query else "")


def chip(page, label):
    return page.locator("[data-pub-chip]", has_text=re.compile(rf"^{label}$"))


def test_review_on_the_calendar_selects_highlights_and_shows_the_waiting_items(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    t = smoke.tournament
    first, second = t.start_date, t.start_date + dt.timedelta(days=1)
    m = changed_match(smoke, first, 10)
    draft = item(smoke, "Draft briefing", second, 9)
    live = item(smoke, "Live briefing", first, 12)
    publish_events(t, [live])

    page.goto(reverse("tournament:dashboard", kwargs={"slug": t.slug}))
    bar = page.locator("[data-publish-bar]")
    expect(bar).to_contain_text("1 change not published")
    expect(bar).to_contain_text("1 calendar item not published")
    expect(bar.locator("[data-publish-bar-newest]")).to_contain_text("newest came in")
    expect(bar.locator("[data-publish-bar-urgent]")).to_contain_text(
        m.code.partition(":")[2] or m.code
    )
    bar.get_by_role("link", name="Review on the calendar").click()

    expect(page).to_have_url(re.compile(r"/calendar/\?.*pub="))
    expect(chip(page, "Not published")).to_have_attribute("aria-pressed", "true")
    expect(chip(page, "Changed since published")).to_have_attribute("aria-pressed", "true")
    expect(chip(page, "Published")).to_have_attribute("aria-pressed", "false")
    # The most urgent item: selected, blinking and on screen; the published one greyed.
    card = page.locator(f'[data-calendar-host] [data-key="match:{m.pk}"]')
    expect(card).to_have_class(re.compile(r"\bsel\b"))
    expect(card).to_have_class(re.compile(r"\bflash\b"))
    expect(card).to_be_in_viewport()
    expect(page.locator(f'[data-calendar-host] [data-key="event:{live.pk}"]')).to_have_class(
        re.compile(r"\bdim\b")
    )
    # Both waiting items are selected, the draft on the next day too.
    expect(page.locator("[data-sel-count]")).to_have_text("2 selected")
    expect(page.locator("[data-pub-open]")).to_have_text(re.compile(r"Publish\s*2\s*▾"))
    page.locator('[data-view-btn="list"]').click()
    expect(page.locator(f'[data-item="event:{draft.pk}"] [data-row-select]')).to_be_checked()
    expect(page.locator(f'[data-item="event:{live.pk}"]')).to_have_class(re.compile(r"is-grey"))


def test_review_scrolls_the_list_to_the_first_waiting_item(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1400, "height": 600})
    t = smoke.tournament
    published = [
        item(smoke, f"Session {i:02d}", t.start_date, 8 + i // 3, (i % 3) * 20) for i in range(24)
    ]
    publish_events(t, published)
    draft = item(smoke, "Late draft", t.start_date, 17)

    page.goto(calendar(smoke, view="list", review=1))
    row = page.locator(f'[data-item="event:{draft.pk}"]')
    expect(row).to_be_in_viewport()
    expect(row.locator("[data-row-select]")).to_be_checked()
    expect(row).to_have_class(re.compile(r"\bflash\b"))
    expect(page.locator(f'[data-item="event:{published[0].pk}"]')).to_have_class(
        re.compile(r"is-grey")
    )
    # The address keeps the chips, not the one-off review.
    assert "review=" not in page.url and "pub=" in page.url


def test_the_chips_filter_the_list_and_publish_sits_beside_select_all(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    t = smoke.tournament
    m = changed_match(smoke, t.start_date, 10)
    draft = item(smoke, "Draft briefing", t.start_date, 11)
    live = item(smoke, "Live briefing", t.start_date, 12)
    publish_events(t, [live])
    page.goto(calendar(smoke, view="list", day=t.start_date.isoformat()))

    def state(key):
        return page.locator(f'[data-item="{key}"]')

    for key in (f"match:{m.pk}", f"event:{draft.pk}", f"event:{live.pk}"):
        expect(state(key)).to_have_attribute("data-state", "show")
    chip(page, "Published").click()
    expect(chip(page, "Published")).to_have_attribute("aria-pressed", "true")
    expect(state(f"event:{live.pk}")).to_have_attribute("data-state", "show")
    expect(state(f"event:{draft.pk}")).to_have_attribute("data-state", "grey")
    expect(state(f"match:{m.pk}")).to_have_attribute("data-state", "grey")
    assert "pub=published" in page.url
    chip(page, "Published").click()
    expect(state(f"event:{draft.pk}")).to_have_attribute("data-state", "show")

    # Publish: in the tools beside Select all, there with nothing selected; "Publish drafts" is gone.
    expect(page.get_by_text("Publish drafts")).to_have_count(0)
    expect(page.locator("[data-selbar]")).to_be_hidden()
    opener = page.locator(".cal2-tools [data-pub-open]")
    expect(opener).to_be_visible()
    expect(page.locator("[data-select-all] + [data-calendar-publish]")).to_have_count(1)
    opener.click()
    expect(page.get_by_role("menuitem", name="Publish the selected", exact=True)).to_be_disabled()
    page.get_by_role("menuitem", name="Select what waits to be published").click()
    expect(page.locator("[data-sel-count]")).to_have_text("2 selected")
    expect(state(f"match:{m.pk}").locator("[data-row-select]")).to_be_checked()
    expect(state(f"event:{draft.pk}").locator("[data-row-select]")).to_be_checked()
    expect(state(f"event:{live.pk}").locator("[data-row-select]")).not_to_be_checked()
