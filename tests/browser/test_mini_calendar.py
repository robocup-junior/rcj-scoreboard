"""The small calendar in the calendar item page's "When and where" card (rounds 2 and 3, #553):
it follows the Day and From-to as they are typed, a drag there writes them back (add and edit),
it shows every planned item, and "One slot per team" plans the teams picked in its pick list."""

import datetime
import json
import zoneinfo

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from core.locations import room
from core.models import TeamEvent


@pytest.fixture
def item(smoke):
    t = smoke.tournament
    tz = zoneinfo.ZoneInfo(t.timezone)
    start = datetime.datetime.combine(t.start_date, datetime.time(10), tzinfo=tz)
    ev = TeamEvent.objects.create(
        tournament=t,
        name="Referee briefing",
        starts_at=start,
        ends_at=start + datetime.timedelta(minutes=30),
    )
    ev.fields.set([room(t, "Main hall")])
    ev.leagues.set([smoke.league])
    return ev


def test_typing_the_time_moves_the_item_in_the_small_calendar(host_page, smoke, item):
    page = host_page
    page.goto(
        reverse("tournament:team_event_edit", kwargs={"slug": smoke.tournament.slug, "pk": item.pk})
    )
    mini = page.locator(".cal2-mini")
    moving = mini.locator(".cal2-prop")
    expect(moving).to_contain_text("10:00-10:30")
    expect(mini.locator("[data-mini-caption]")).to_contain_text("08:30\u201312:00")
    expect(mini.locator(".cal2-lh")).to_contain_text(["Main hall"])

    # From first: 14:00 is after To (10:30), so the page says so and Save does not send.
    page.locator("[data-item-from]").fill("14:00")
    error = page.locator("[data-when-error]")
    expect(error).to_have_text("From must be before To.")
    page.get_by_role("button", name="Save", exact=True).click()
    expect(error).to_be_visible()
    assert "/edit/" in page.url
    item.refresh_from_db()
    assert item.starts_at.astimezone(zoneinfo.ZoneInfo(smoke.tournament.timezone)).hour == 10

    page.locator("[data-item-to]").fill("14:30")
    expect(error).to_be_hidden()
    expect(moving).to_contain_text("14:00-14:30")
    expect(mini.locator("[data-mini-caption]")).to_contain_text("12:30\u201316:00")
    # What is typed is what Save would send, at once (no wait for the server).
    items = json.loads(page.locator('[name="items_json"]').input_value())
    assert items[0]["start"].endswith("T14:00") and items[0]["end"].endswith("T14:30")

    # A drag of 30 minutes down in the small calendar writes the new time back. Wait for the
    # warnings check first: its answer draws the item again.
    page.wait_for_timeout(500)  # the check waits 400 ms after the last keystroke
    page.wait_for_load_state("networkidle")
    moving.hover(position={"x": 10, "y": 5})
    box = moving.bounding_box()
    page.mouse.down()
    page.mouse.move(box["x"] + 10, box["y"] + 5 + 45, steps=6)  # 1.5 px a minute
    page.mouse.up()
    expect(page.locator("[data-item-from]")).to_have_value("14:30")
    expect(page.locator("[data-item-to]")).to_have_value("15:00")


def add_url(smoke):
    return reverse("tournament:team_event_create", kwargs={"slug": smoke.tournament.slug})


def drag_down(page, card, px):
    card.hover(position={"x": 10, "y": 5})
    box = card.bounding_box()
    page.mouse.down()
    page.mouse.move(box["x"] + 10, box["y"] + 5 + px, steps=6)
    page.mouse.up()


def test_a_new_item_has_no_category_and_a_drag_fills_day_from_and_to(host_page, smoke):
    page = host_page
    page.goto(add_url(smoke))
    expect(page.locator('input[name="categories"]:checked')).to_have_count(0)
    moving = page.locator(".item-card .cal2-mini .cal2-prop")
    expect(moving).to_have_count(1)
    expect(page.locator("[data-place-status]")).to_have_text("1 calendar item scheduled")
    page.wait_for_load_state("networkidle")
    start = page.locator("[data-item-from]").input_value()
    h, m = (int(x) for x in start.split(":"))
    later = f"{h + (m + 30) // 60:02d}:{(m + 30) % 60:02d}"
    drag_down(page, moving, 45)  # 1.5 px a minute: 30 minutes later
    expect(page.locator("[data-item-from]")).to_have_value(later)
    to = page.locator("[data-item-to]").input_value()
    assert int(to[:2]) * 60 + int(to[3:]) - (h * 60 + m + 30) == 60
    items = json.loads(page.locator('[name="items_json"]').input_value())
    assert items[0]["start"].endswith("T" + later)


def test_multiple_times_shows_every_planned_item(host_page, smoke):
    page = host_page
    page.goto(add_url(smoke))
    page.get_by_label("Multiple times").check()
    page.locator('input[name="instances"]').fill("4")
    expect(page.locator("[data-place-status]")).to_have_text("4 calendar items scheduled")
    days = page.locator("[data-mini-days] button")
    expect(days).to_have_count(3)  # the three tournament days
    counts = [int(t.rsplit("·", 1)[1]) for t in days.all_text_contents()]
    assert sum(counts) == 4
    expect(days.first).to_have_attribute("aria-pressed", "true")
    for n, button in enumerate(days.all()):
        button.click()
        expect(button).to_have_attribute("aria-pressed", "true")
        expect(page.locator(".cal2-mini .cal2-prop")).to_have_count(counts[n])


def test_picking_two_teams_plans_two_slots(host_page, smoke):
    from core.tests.factories import TeamFactory

    for name in ("Alpha", "Bravo", "Charlie"):
        TeamFactory(league=smoke.league, name=name)
    page = host_page
    page.goto(add_url(smoke))
    page.get_by_label("One slot per team").check()
    pick = page.locator("[data-slot-pick]")
    expect(pick.locator(".pl-search")).to_be_visible()  # the standard pick list: search on top
    expect(pick).to_contain_text("Smoke League")  # grouped by league
    pick.get_by_label("Alpha").check()
    pick.get_by_label("Charlie").check()
    expect(page.locator("[data-slot-count]")).to_have_text("2 teams → 2 slots.")
    expect(page.locator("[data-place-status]")).to_have_text("2 calendar items scheduled")
    items = json.loads(page.locator('[name="items_json"]').input_value())
    assert sorted(i["name"] for i in items) == ["Calendar item: Alpha", "Calendar item: Charlie"]


def test_scheduling_without_a_category_places_every_instance_under_the_typed_name(host_page, smoke):
    page = host_page
    page.goto(add_url(smoke))
    expect(page.locator("[data-place-status]")).to_have_text("1 calendar item scheduled")
    expect(page.locator('input[name="categories"]:checked')).to_have_count(0)
    page.locator('input[name="name"]').fill("Lunch talk")
    page.get_by_label("Multiple times").check()
    page.locator('input[name="instances"]').fill("2")
    page.get_by_role("button", name="Schedule the calendar items").click()
    expect(page.locator("[data-place-status]")).to_have_text("2 calendar items scheduled")
    expect(page.locator("[data-check-error]")).to_be_hidden()
    items = json.loads(page.locator('[name="items_json"]').input_value())
    assert [i["name"] for i in items] == ["Lunch talk 1/2", "Lunch talk 2/2"]
    # Both drawn: on one day together, or one button per day with the day's item.
    days = page.locator("[data-mini-days] button")
    shown = page.locator(".cal2-mini .cal2-prop")
    if days.count():
        for n, button in enumerate(days.all()):
            button.click()
            expect(shown).to_have_count(1)
            expect(shown).to_contain_text(f"Lunch talk {n + 1}/2")
    else:
        expect(shown).to_have_count(2)


@pytest.mark.console_errors_ok("the plan request is aborted on purpose: the browser logs it")
def test_a_plan_request_that_gets_no_answer_says_so(host_page, smoke):
    page = host_page
    page.goto(add_url(smoke))
    expect(page.locator("[data-place-status]")).to_have_text("1 calendar item scheduled")
    page.route("**/calendar/events/plan/", lambda route: route.abort())
    page.get_by_role("button", name="Schedule the calendar items").click()
    reached = "The server could not be reached. Try again in a moment."
    expect(page.locator("[data-place-status]")).to_have_text(reached)
    expect(page.locator("[data-check-error]")).to_have_text(reached)
