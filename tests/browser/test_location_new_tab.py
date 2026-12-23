"""A location the calendar item's search does not find is set up in a new tab (#714): Save
there ticks it on the item and closes the tab. The item keeps both rooms, and team slots are
planned again after a room is added."""

import re

import pytest
from playwright.sync_api import expect

from core.fields.locations import room
from core.models import Field, TeamEvent

PLAN = "**/calendar/events/plan/"


def set_up(page, context, name):
    """Search the item's locations for ``name`` and press "Set up"; returns the new tab."""
    search = page.locator("[data-loc-pick] .pl-search")
    if not search.is_visible():
        page.locator("[data-loc-chips]").get_by_role("button", name="+ add location").click()
    search.fill(name)
    missing = page.locator("[data-loc-missing]")
    expect(missing).to_contain_text(f"No location called “{name}”.")
    with context.expect_page() as opened:
        missing.locator("[data-loc-setup]").click()
    tab = opened.value
    tab.wait_for_load_state()
    expect(tab.locator("[data-loc-prefix]")).to_have_value(name)
    return tab


def save(tab):
    with tab.expect_event("close"):
        tab.locator("[data-loc-save]").click()


@pytest.mark.console_errors_ok(
    "two rooms need confirmation (400), and a plan request is aborted on purpose"
)
def test_a_room_set_up_in_another_tab_is_ticked_kept_and_slots_are_planned_again(
    host_page, smoke, context
):
    page = host_page
    t = smoke.tournament
    day = t.start_date.isoformat()

    # Stage 1, a room set up in another tab is ticked on the item; the plan for it is still on
    # its way when the item is submitted, and the item keeps both rooms.
    first = room(t, "Room A")
    page.goto(
        f"/t/{t.slug}/team-events/new/?name=Quiz&kind=lunch&start=10:00&end=11:00&date={day}"
        f"&tables={first.pk}&leagues={smoke.league.pk}"
    )
    expect(page.locator(".cal2-mini .cal2-prop")).to_be_visible()
    tab = set_up(page, context, "Room B")
    held = []
    page.route(PLAN, lambda route: held.append(route))
    with page.expect_request(PLAN):
        save(tab)
    room_b = Field.objects.get(tournament=t, name="Room B")
    assert room_b.group == Field.Group.ROOM
    expect(page.locator(f'[data-loc-pick] input[value="{room_b.pk}"]')).to_be_checked()
    expect(page.locator("[data-loc-added]")).to_have_text("Room B added and ticked.")
    page.get_by_role("button", name="Add calendar items").click()
    held[0].continue_()
    # Holding two rooms needs confirmation. A stale single-room plan would skip it.
    page.get_by_role("button", name="Add anyway").click()
    page.wait_for_url(re.compile(r"/calendar/"))
    page.unroute(PLAN)
    item = TeamEvent.objects.get(tournament=t, name="Quiz")
    assert set(item.fields.values_list("name", flat=True)) == {"Room A", "Room B"}

    # Stage 2, team slots need a new assignment after a room is added; the request fails once.
    known = set(TeamEvent.objects.values_list("pk", flat=True))
    page.goto(
        f"/t/{t.slug}/team-events/new/?name=Quizslots&kind=briefing&when=per_team&date={day}"
        f"&start=17:00&end=18:00&tables={first.pk}&leagues={smoke.league.pk}"
    )
    expect(page.locator(".cal2-mini .cal2-prop").first).to_be_visible()
    page.route(PLAN, lambda route: route.abort(), times=1)
    save(set_up(page, context, "Room C"))
    expect(page.locator("[data-check-error]")).to_be_visible()
    add = page.get_by_role("button", name="Add calendar items")
    add.click()
    assert not TeamEvent.objects.filter(tournament=t).exclude(pk__in=known).exists()
    page.get_by_role("button", name="Schedule the calendar items").click()
    expect(page.locator("[data-check-error]")).to_be_hidden()
    add.click()
    page.wait_for_url(re.compile(r"/calendar/"))
    items = TeamEvent.objects.filter(tournament=t).exclude(pk__in=known)
    assert set(items.values_list("fields__name", flat=True)) == {"Room A", "Room C"}
