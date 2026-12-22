"""The small calendar in the calendar item page's "When and where" card (rounds 2 and 3, #553):
it follows the Day and From-to as they are typed, a drag there writes them back (add and edit),
it shows every planned item, and "One slot per team" plans the teams picked in its pick list."""

import datetime
import itertools
import json
import re
import zoneinfo

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from core.fields.locations import room
from core.models import TeamEvent
from tests.browser.conftest import open_picklist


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


def test_the_small_calendar_follows_typing_and_a_drag_writes_back_on_the_edit_page(
    host_page, smoke, item
):
    page = host_page
    page.goto(
        reverse("tournament:team_event_edit", kwargs={"slug": smoke.tournament.slug, "pk": item.pk})
    )
    mini = page.locator(".cal2-mini")
    moving = mini.locator(".cal2-prop")
    from_in, to_in = page.locator("[data-item-from]"), page.locator("[data-item-to]")
    # Stage 1, the page as loaded: the item is drawn where it is.
    expect(moving).to_contain_text("10:00-10:30")
    expect(mini.locator("[data-mini-caption]")).to_contain_text("08:30\u201312:00")
    expect(mini.locator(".cal2-lh")).to_contain_text(["Main hall"])

    # Stage 2, a check answering mid-drag keeps the drag. Wait for the load's own check first.
    page.wait_for_load_state("networkidle")
    box = grab(page, moving)
    before = page.evaluate("RCJCalendar.proposed()")
    page.mouse.down()
    page.mouse.move(box["x"] + 10, box["y"] + 5 + 45, steps=6)  # 30 minutes down
    # The answer to an earlier check redraws the items while the button is still down.
    page.evaluate("(items) => RCJCalendar.setProposed(items)", before)
    page.mouse.move(box["x"] + 10, box["y"] + 5 + 90, steps=6)  # 60 minutes down
    page.evaluate("(items) => RCJCalendar.setProposed(items)", before)  # and once more, at release
    page.mouse.up()
    expect(from_in).to_have_value("11:00")
    expect(to_in).to_have_value("11:30")

    # Stage 3, typing the time. From first: 14:00 is after To (11:30), so the page says so and
    # Save does not send.
    from_in.fill("14:00")
    error = page.locator("[data-when-error]")
    expect(error).to_have_text("From must be before To.")
    page.get_by_role("button", name="Save", exact=True).click()
    expect(error).to_be_visible()
    assert "/edit/" in page.url
    item.refresh_from_db()
    assert item.starts_at.astimezone(zoneinfo.ZoneInfo(smoke.tournament.timezone)).hour == 10

    # The check that follows the last keystroke answers and draws the item again; wait for it
    # before the drag.
    with page.expect_response(lambda r: "/calendar/events/probe/" in r.url):
        to_in.fill("14:30")
    expect(error).to_be_hidden()
    expect(moving).to_contain_text("14:00-14:30")
    expect(mini.locator("[data-mini-caption]")).to_contain_text("12:30\u201316:00")
    # What is typed is what Save would send, at once (no wait for the server).
    items = json.loads(page.locator('[name="items_json"]').input_value())
    assert items[0]["start"].endswith("T14:00") and items[0]["end"].endswith("T14:30")

    # Stage 4, a drag of 30 minutes down in the small calendar writes the new time back.
    box = grab(page, moving)
    page.mouse.down()
    page.mouse.move(box["x"] + 10, box["y"] + 5 + 45, steps=6)  # 1.5 px a minute
    page.mouse.up()
    expect(from_in).to_have_value("14:30")
    expect(to_in).to_have_value("15:00")


def grab(page, card):
    """Hover ``card``'s top left and return its box. A check's answer may redraw the item in
    between, leaving a detached element with no box: hover the new one."""
    for _ in range(20):
        card.hover(position={"x": 10, "y": 5})
        box = card.bounding_box()
        if box:
            return box
    raise AssertionError("the item kept being redrawn")


def add_url(smoke):
    return reverse("tournament:team_event_create", kwargs={"slug": smoke.tournament.slug})


def drag_down(page, card, px):
    card.hover(position={"x": 10, "y": 5})
    box = card.bounding_box()
    page.mouse.down()
    page.mouse.move(box["x"] + 10, box["y"] + 5 + px, steps=6)
    page.mouse.up()


def test_the_new_item_page_drag_multiple_times_names_and_save(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 900})
    page.goto(add_url(smoke))
    # Stage 1, a new item has no category and a drag fills Day, From and To.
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

    # Stage 2, multiple times shows every planned item at once (wide screen).
    multiple_times_shows_every_planned_item(page)

    # Stage 3, with no category every instance goes under the typed name.
    page.locator('input[name="name"]').fill("Lunch talk")
    page.locator('input[name="instances"]').fill("2")
    page.get_by_role("button", name="Schedule the calendar items").click()
    expect(page.locator("[data-place-status]")).to_have_text("2 calendar items scheduled")
    expect(page.locator("[data-check-error]")).to_be_hidden()
    items = json.loads(page.locator('[name="items_json"]').input_value())
    assert [i["name"] for i in items] == ["Lunch talk 1/2", "Lunch talk 2/2"]
    expect(page.locator(".cal2-mini .cal2-prop")).to_have_count(2)  # both drawn at once

    # Stage 4, a bad time, then multiple times, still saves (a fresh page: it ends in a save).
    page.goto(add_url(smoke))
    expect(page.locator("[data-place-status]")).to_have_text("1 calendar item scheduled")
    page.locator('input[name="name"]').fill("Quiz")
    page.get_by_role("button", name="Add Lunch").click()
    page.get_by_role("button", name="+ search or pick to add").click()
    page.get_by_label("Everyone in the tournament").check()
    # A placement still on its way is dropped once the time is wrong: no wait needed.
    page.locator("[data-item-to]").fill("")
    expect(page.locator("[data-when-error]")).to_have_text("Give a day, a From and a To.")
    page.get_by_label("Multiple times").check()
    page.locator('input[name="instances"]').fill("2")
    expect(page.locator("[data-place-status]")).to_have_text("2 calendar items scheduled")
    page.get_by_role("button", name="Add calendar items").click()
    page.wait_for_url(re.compile(r"/calendar/"))
    names = TeamEvent.objects.filter(tournament=smoke.tournament).values_list("name", flat=True)
    assert sorted(names) == ["Quiz 1/2", "Quiz 2/2"]

    # Stage 5, the same multiple times on a phone: short day names, every item still draggable.
    page.set_viewport_size({"width": 390, "height": 900})
    page.goto(add_url(smoke))
    multiple_times_shows_every_planned_item(page)


def multiple_times_shows_every_planned_item(page):
    page.get_by_label("Multiple times").check()
    page.locator('input[name="instances"]').fill("4")
    expect(page.locator("[data-place-status]")).to_have_text("4 calendar items scheduled")
    # Every planned day side by side, every item drawn: no day to pick.
    mini = page.locator(".cal2-mini")
    expect(mini.locator(".cal2-prop")).to_have_count(4)
    items = json.loads(page.locator('[name="items_json"]').input_value())
    for day in sorted({i["start"][:10] for i in items}):
        d = datetime.date.fromisoformat(day)  # in full, or short when the day is narrow
        expect(mini).to_contain_text(re.compile(f"{d:%A} {d.day} {d:%B}|{d:%a} {d.day} {d:%b}"))
    # Each is draggable where it is: the last one 30 minutes later.
    page.wait_for_load_state("networkidle")
    last = mini.locator(".cal2-prop").filter(has_text="4/4")
    last.scroll_into_view_if_needed()
    drag_down(page, last, 45)  # 1.5 px a minute
    start = datetime.datetime.fromisoformat(items[3]["start"]) + datetime.timedelta(minutes=30)
    expect(page.locator('[name="items_json"]')).to_have_value(
        re.compile(re.escape(f'"start":"{start:%Y-%m-%dT%H:%M}"'))
    )
    # Dropped on another day's column, it moves to that day.
    page.wait_for_load_state("networkidle")
    first_day = mini.locator(f'.cal2-dbody[data-day="{items[0]["start"][:10]}"]')
    first_day.scroll_into_view_if_needed()
    target = first_day.bounding_box()
    last.hover(position={"x": 10, "y": 5})
    box = last.bounding_box()
    page.mouse.down()
    page.mouse.move(target["x"] + 20, box["y"] + 5, steps=8)
    page.mouse.up()
    moved = f'"start":"{items[0]["start"][:10]}T{start:%H:%M}"'
    expect(page.locator('[name="items_json"]')).to_have_value(re.compile(re.escape(moved)))


def test_a_proposed_item_beside_a_match_and_team_slots_in_their_rooms(host_page, smoke):
    from core.tests.factories import TeamFactory

    t = smoke.tournament
    tz = zoneinfo.ZoneInfo(t.timezone)
    match = smoke.matches[0]
    match.scheduled_start = datetime.datetime.combine(t.start_date, datetime.time(10), tzinfo=tz)
    match.save()
    for name in ("Alpha", "Bravo", "Charlie"):
        TeamFactory(league=smoke.league, name=name)
    main, side = room(t, "Main hall"), room(t, "Side hall")
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 900})

    # Stage 1, a proposed item on a match sits beside it and the checks warn.
    page.goto(
        add_url(smoke)
        + f"?date={t.start_date.isoformat()}&start=10:00&end=11:00&tables={match.field_id}"
    )
    mini = page.locator(".cal2-mini")
    item, card = mini.locator(".cal2-prop"), mini.locator(".cal2-m").filter(has_text=match.code)
    expect(item).to_have_count(1)
    expect(card).to_have_count(1)
    a, b = item.bounding_box(), card.bounding_box()
    assert a["x"] >= b["x"] + b["width"] - 1 or b["x"] >= a["x"] + a["width"] - 1  # side by side
    expect(page.locator("[data-proposed-warnings]")).to_contain_text(match.code)

    # Stage 2, picking two teams plans two slots.
    page.goto(add_url(smoke) + f"?tables={main.pk}")
    page.get_by_label("One slot per team").check()
    pick = page.locator("[data-slot-pick]")
    open_picklist(pick)
    expect(pick.locator(".pl-search")).to_be_visible()  # the standard pick list: search on top
    expect(pick).to_contain_text("Smoke League")  # grouped by league
    pick.get_by_label("Alpha").check()
    pick.get_by_label("Charlie").check()
    expect(page.locator("[data-slot-count]")).to_have_text("2 teams \u2192 2 slots.")
    expect(page.locator("[data-place-status]")).to_have_text("2 calendar items scheduled")
    out = page.locator('[name="items_json"]')
    items = json.loads(out.input_value())
    assert sorted(i["name"] for i in items) == ["Calendar item: Alpha", "Calendar item: Charlie"]

    # Stage 3, one team's slot dragged to another room stays there. Wait for Alpha's own plan:
    # a plan answer still on its way redraws the small calendar.
    pick.get_by_role("checkbox", name="Charlie").uncheck()
    expect(out).to_have_value(re.compile(r"^(?![\s\S]*Charlie)[\s\S]*Calendar item: Alpha"))
    planned = json.loads(out.input_value())[0]
    assert planned["tables"] == [main.pk]
    moving = mini.locator(".cal2-prop")
    expect(moving).to_contain_text("Calendar item: Alpha")
    moving.scroll_into_view_if_needed()
    # The page's timers stop here: a re-plan the drag might schedule (400 ms) runs only on run_for.
    now = datetime.datetime.now(datetime.UTC)
    page.clock.install(time=now)
    page.clock.pause_at(now + datetime.timedelta(seconds=1))
    head = mini.locator(".cal2-lh", has_text="Side hall").bounding_box()
    box = grab(page, moving)
    page.mouse.down()
    page.mouse.move(head["x"] + head["width"] / 2, box["y"] + 5 + 45, steps=8)  # 30 min later
    page.mouse.up()

    start = datetime.datetime.fromisoformat(planned["start"]) + datetime.timedelta(minutes=30)
    want = f'"start":"{start:%Y-%m-%dT%H:%M}"'
    expect(out).to_have_value(re.compile(re.escape(want)))
    page.clock.run_for(1000)
    # A re-plan, had one run, says "Placing\u2026" until its answer is in.
    expect(page.locator("[data-place-status]")).to_have_text("1 calendar item scheduled")
    items = json.loads(out.input_value())
    assert len(items) == 1
    assert items[0]["start"] == f"{start:%Y-%m-%dT%H:%M}"
    assert items[0]["tables"] == [side.pk]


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


def card(page, heading):
    return page.locator(".item-card").filter(
        has=page.get_by_role("heading", name=heading, exact=True)
    )


def assert_one_column(page, time_card, below):
    """The cards stack in one column, the small calendar inside the time card, the action row
    under the last card at its left edge."""
    boxes = [card(page, time_card).bounding_box()]
    boxes += [card(page, name).bounding_box() for name in below]
    for upper, lower in itertools.pairwise(boxes):
        assert lower["y"] >= upper["y"] + upper["height"] - 1
        assert abs(lower["x"] - upper["x"]) < 2
    mini = page.locator("#cal-app").bounding_box()
    outer = boxes[0]
    assert outer["x"] <= mini["x"] and mini["x"] + mini["width"] <= outer["x"] + outer["width"]
    assert outer["y"] <= mini["y"] and mini["y"] + mini["height"] <= outer["y"] + outer["height"]
    actions = page.locator(".item-actions").bounding_box()
    assert actions["y"] >= boxes[-1]["y"] + boxes[-1]["height"] - 1
    assert abs(actions["x"] - outer["x"]) < 2
    # On a phone the cards give their inputs and the small calendar the width.
    screen = page.viewport_size["width"]
    if screen < 640:
        assert outer["width"] >= screen - 32 and mini["width"] >= screen - 60


def test_the_item_and_run_pages_are_one_column(host_page, smoke):
    from core.tests.factories import TeamFactory
    from rescue.tests.factories import RescueFieldFactory, RescueRunFactory
    from rescue.tests.views_helpers import _run_stage

    page = host_page
    slug = smoke.tournament.slug
    stage = _run_stage(smoke.tournament)
    team = TeamFactory(league=stage.league, name="Line Bot")
    tz = zoneinfo.ZoneInfo(smoke.tournament.timezone)
    run = RescueRunFactory(
        stage=stage,
        team=team,
        field=RescueFieldFactory(tournament=smoke.tournament, name="Line A"),
        start_time=datetime.datetime.combine(
            smoke.tournament.start_date, datetime.time(10), tzinfo=tz
        ),
    )
    run_url = reverse(
        "rescue:stage_run",
        kwargs={"slug": slug, "abbrev": stage.league.abbrev, "pk": stage.pk, "run_pk": run.pk},
    )
    for width in (1600, 390):
        page.set_viewport_size({"width": width, "height": 900})
        page.goto(add_url(smoke))
        expect(page.locator(".cal2-mini .cal2-prop")).to_have_count(1)
        assert_one_column(page, "When and where", ["People", "Who it is for", "Checks"])

        page.goto(run_url)
        expect(page.locator(".cal2-mini .cal2-prop")).to_have_count(1)
        assert_one_column(page, f"Run {run.reference}", ["Line Bot that day"])
