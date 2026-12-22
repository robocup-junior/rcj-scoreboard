"""A location the calendar item's search does not find is set up in a new tab (#714): Save
there ticks it on the item and closes the tab, from any tab set up from the item, and the small
calendar shows the item in the new room's column; with the item's tab gone the page says Saved
and links back."""

import datetime
import re
import zoneinfo

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from core.fields.locations import room
from core.models import Field, TeamEvent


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


def test_rooms_set_up_in_other_tabs_are_ticked_on_the_item_page(host_page, smoke, context):
    page = host_page
    t = smoke.tournament
    Field.objects.create(tournament=t, group=Field.Group.ROOM, name="Room  D", short_name="RD")
    page.goto(f"/t/{t.slug}/team-events/new/")
    pick = page.locator("[data-loc-pick]")

    # Stage 1, the search finds a stored name with more spaces.
    page.locator("[data-loc-chips]").get_by_role("button", name="+ add location").click()
    page.locator("[data-loc-pick] .pl-search").fill("Room D")
    expect(pick.locator("[data-pl-row]").filter(has_text="Room D")).to_be_visible()
    expect(page.locator("[data-loc-missing]")).to_be_hidden()

    # Stage 2, a new room set up in another tab is ticked on the item.
    tab = set_up(page, context, "Room B")
    expect(tab.locator("[data-loc-from-item]")).to_be_visible()
    save(tab)
    room_b = Field.objects.get(tournament=t, name="Room B")
    assert room_b.group == Field.Group.ROOM
    expect(pick.locator(f'input[value="{room_b.pk}"]')).to_be_checked()
    expect(page.locator("[data-loc-added]")).to_have_text("Room B added and ticked.")
    expect(page.locator("[data-loc-missing]")).to_be_hidden()

    # Stage 3, a room saved in an earlier setup tab is ticked too, from any tab set up here.
    first = set_up(page, context, "Room C")
    page.bring_to_front()
    second = set_up(page, context, "Room E")
    save(first)
    room_c = Field.objects.get(tournament=t, name="Room C")
    expect(pick.locator(f'input[value="{room_c.pk}"]')).to_be_checked()
    expect(page.locator("[data-loc-added]")).to_have_text("Room C added and ticked.")
    save(second)
    room_e = Field.objects.get(tournament=t, name="Room E")
    expect(pick.locator(f'input[value="{room_e.pk}"]')).to_be_checked()
    expect(pick.locator(f'input[value="{room_c.pk}"]')).to_be_checked()

    # Stage 4, with the item page loaded again the setup tab stays on "saved".
    tab = set_up(page, context, "Room F")
    page.reload()
    tab.locator("[data-loc-save]").click()
    expect(tab.get_by_role("heading", name="Room F is added")).to_be_visible()
    expect(tab.locator("[data-loc-back]")).to_be_visible()
    # A tab that must NOT close raises no event to wait on: 300 ms is time enough for an
    # answer that would close it.
    page.wait_for_timeout(300)
    assert not tab.is_closed()
    assert Field.objects.filter(tournament=t, name="Room F").exists()


def test_the_saved_page_links_back_and_the_small_calendar_shows_the_new_room(
    host_page, smoke, context
):
    page = host_page
    t = smoke.tournament
    slug = t.slug
    # Stage 1, with the items tab gone the saved page links back.
    back = f"/t/{slug}/team-events/new/"
    page.goto(f"/t/{slug}/fields/add/?sport=rooms&from=item&name=Room+G&next={back}")
    page.locator("[data-loc-save]").click()
    expect(page.get_by_role("heading", name="Room G is added")).to_be_visible()
    link = page.locator("[data-loc-back]")
    expect(link).to_have_text("Back to the calendar item")
    expect(link).to_have_attribute("href", back)
    assert Field.objects.filter(tournament=t, name="Room G").exists()
    link.click()
    expect(page).to_have_url(f"{page.url.split('/t/')[0]}{back}")

    # Stage 2, the small calendar shows the item in the new room's column.
    tz = zoneinfo.ZoneInfo(t.timezone)
    start = datetime.datetime.combine(t.start_date, datetime.time(10), tzinfo=tz)
    item = TeamEvent.objects.create(
        tournament=t,
        name="Referee briefing",
        starts_at=start,
        ends_at=start + datetime.timedelta(minutes=30),
    )
    item.leagues.set([smoke.league])
    page.goto(reverse("tournament:team_event_edit", kwargs={"slug": slug, "pk": item.pk}))
    mini = page.locator(".cal2-mini")
    expect(mini.locator(".cal2-lh.lane")).to_have_text("Calendar items")
    expect(page.locator("[data-edit-line]")).to_contain_text("no location")
    save(set_up(page, context, "Room B"))
    expect(mini.locator(".cal2-lh").filter(has_text="Room B")).to_be_visible()
    expect(mini.locator(".cal2-lh.lane")).to_have_count(0)
    expect(page.locator("[data-edit-line]")).to_contain_text("Room B")


def _answer_plan(held, fail):
    return lambda route: route.abort() if fail else held.append(route)


@pytest.mark.console_errors_ok(
    "two rooms need confirmation (400), and a plan request is aborted on purpose"
)
def test_a_second_setup_tab_keeps_both_rooms_and_team_slots_need_a_new_assignment(
    host_page, smoke, context
):
    """Open and save a second tab, then submit the item while its new plan is unavailable."""
    page = host_page
    t = smoke.tournament
    plan = "**/calendar/events/plan/"

    # Stages 1 and 2: the new plan is still pending, or has failed, when the item is submitted.
    # Each case has its own hour, and only one is a lunch: a second lunch window on the day, or
    # an item of an earlier case at the same time, would add a warning of its own.
    for placement, kind, hours in (
        ("pending", "lunch", "start=10:00&end=11:00"),
        ("failed", "briefing", "start=14:00&end=15:00"),
    ):
        first = room(t, f"Room A {placement}")
        page.goto(
            f"/t/{t.slug}/team-events/new/?name=Quiz{placement}&kind={kind}&{hours}"
            f"&date={t.start_date.isoformat()}&tables={first.pk}&leagues={smoke.league.pk}"
        )
        expect(page.locator(".cal2-mini .cal2-prop")).to_be_visible()
        tab = set_up(page, context, f"Room B {placement}")
        held = []
        fail = placement == "failed"
        page.route(plan, _answer_plan(held, fail))
        with page.expect_request(plan):
            save(tab)
        if fail:
            expect(page.locator("[data-check-error]")).to_be_visible()
        page.get_by_role("button", name="Add calendar items").click()
        if held:
            held[0].continue_()
        # Holding two rooms needs confirmation. A stale single-room plan would skip it.
        page.get_by_role("button", name="Add anyway").click()
        page.wait_for_url(re.compile(r"/calendar/"))
        page.unroute(plan)
        item = TeamEvent.objects.get(tournament=t, name=f"Quiz{placement}")
        assert set(item.fields.values_list("name", flat=True)) == {
            f"Room A {placement}",
            f"Room B {placement}",
        }, placement

    # Stage 3: team slots need a new assignment after a room is added; the first request fails.
    known = set(TeamEvent.objects.values_list("pk", flat=True))
    first = room(t, "Room A slots")
    page.goto(
        f"/t/{t.slug}/team-events/new/?name=Quizslots&kind=briefing&when=per_team"
        f"&date={t.start_date.isoformat()}&start=17:00&end=18:00&tables={first.pk}&leagues={smoke.league.pk}"
    )
    expect(page.locator(".cal2-mini .cal2-prop").first).to_be_visible()
    page.route(plan, lambda route: route.abort(), times=1)
    save(set_up(page, context, "Room B slots"))
    expect(page.locator("[data-check-error]")).to_be_visible()
    add = page.get_by_role("button", name="Add calendar items")
    add.click()
    assert not TeamEvent.objects.filter(tournament=t).exclude(pk__in=known).exists()
    page.get_by_role("button", name="Schedule the calendar items").click()
    expect(page.locator("[data-check-error]")).to_be_hidden()
    add.click()
    page.wait_for_url(re.compile(r"/calendar/"))
    items = TeamEvent.objects.filter(tournament=t).exclude(pk__in=known)
    assert set(items.values_list("fields__name", flat=True)) == {"Room A slots", "Room B slots"}
