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
    Field.objects.create(tournament=t, group=Field.Group.ROOM, name="Room  D", short_name="RD")
    page.goto(
        f"/t/{t.slug}/team-events/new/?name=Quiz&kind=lunch&start=10:00&end=11:00&date={day}"
        f"&tables={first.pk}&leagues={smoke.league.pk}"
    )
    expect(page.locator(".cal2-mini .cal2-prop")).to_be_visible()
    # The search finds a stored name with more spaces.
    page.locator("[data-loc-chips]").get_by_role("button", name="+ add location").click()
    page.locator("[data-loc-pick] .pl-search").fill("Room D")
    expect(page.locator("[data-loc-pick] [data-pl-row]").filter(has_text="Room D")).to_be_visible()
    expect(page.locator("[data-loc-missing]")).to_be_hidden()
    tab = set_up(page, context, "Room B")
    held = []
    page.route(PLAN, lambda route: held.append(route))
    with page.expect_request(PLAN):
        save(tab)
    room_b = Field.objects.get(tournament=t, name="Room B")
    assert room_b.group == Field.Group.ROOM
    expect(page.locator(f'[data-loc-pick] input[value="{room_b.pk}"]')).to_be_checked()
    expect(page.locator("[data-loc-added]")).to_have_text("Room B added and ticked.")
    # The small calendar gets a column for the new room.
    expect(page.locator(".cal2-mini .cal2-lh").filter(has_text="Room B")).to_be_visible()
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
    # With the item page loaded again, the setup tab stays on "saved": the answer that would
    # have ticked the room must not close it.
    stay = set_up(page, context, "Room E")
    page.reload()
    expect(page.locator(".cal2-mini .cal2-prop").first).to_be_visible()
    stay.locator("[data-loc-save]").click()
    expect(stay.get_by_role("heading", name="Room E is added")).to_be_visible()
    expect(stay.locator("[data-loc-back]")).to_be_visible()
    # A tab that must NOT close raises no event to wait on: 300 ms is time enough for an
    # answer that would close it.
    page.wait_for_timeout(300)
    assert not stay.is_closed()
    assert Field.objects.filter(tournament=t, name="Room E").exists()
    # Two setup tabs at once: the one opened first is still heard after the second opens.
    earlier = set_up(page, context, "Room C")
    page.bring_to_front()
    later = set_up(page, context, "Room F")
    with page.expect_response(PLAN):
        save(earlier)
    room_c = Field.objects.get(tournament=t, name="Room C")
    expect(page.locator(f'[data-loc-pick] input[value="{room_c.pk}"]')).to_be_checked()
    page.route(PLAN, lambda route: route.abort(), times=1)
    save(later)
    room_f = Field.objects.get(tournament=t, name="Room F")
    expect(page.locator(f'[data-loc-pick] input[value="{room_f.pk}"]')).to_be_checked()
    unreached = "The server could not be reached. Try again in a moment."
    expect(page.locator("[data-check-error]")).to_have_text(unreached)
    expect(page.locator("[data-place-status]")).to_have_text(unreached)
    add = page.get_by_role("button", name="Add calendar items")
    add.click()
    assert not TeamEvent.objects.filter(tournament=t).exclude(pk__in=known).exists()
    page.get_by_role("button", name="Schedule the calendar items").click()
    expect(page.locator("[data-check-error]")).to_be_hidden()
    add.click()
    page.wait_for_url(re.compile(r"/calendar/"))
    items = TeamEvent.objects.filter(tournament=t).exclude(pk__in=known)
    assert set(items.values_list("fields__name", flat=True)) == {"Room A", "Room C", "Room F"}

    # Stage 3, with the items tab gone the saved page links back to the item.
    back = f"/t/{t.slug}/team-events/new/"
    page.goto(f"/t/{t.slug}/fields/add/?sport=rooms&from=item&name=Room+G&next={back}")
    page.locator("[data-loc-save]").click()
    expect(page.get_by_role("heading", name="Room G is added")).to_be_visible()
    link = page.locator("[data-loc-back]")
    expect(link).to_have_text("Back to the calendar item")
    expect(link).to_have_attribute("href", back)
    assert Field.objects.filter(tournament=t, name="Room G").exists()
    link.click()
    expect(page).to_have_url(f"{page.url.split('/t/')[0]}{back}")
