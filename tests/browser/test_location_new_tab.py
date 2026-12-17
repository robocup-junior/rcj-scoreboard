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


def test_a_new_room_set_up_in_another_tab_is_ticked_on_the_item(host_page, smoke, context):
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/team-events/new/")
    tab = set_up(page, context, "Room B")
    expect(tab.locator("[data-loc-from-item]")).to_be_visible()
    save(tab)

    room = Field.objects.get(tournament=smoke.tournament, name="Room B")
    assert room.group == Field.Group.ROOM
    expect(page.locator(f'[data-loc-pick] input[value="{room.pk}"]')).to_be_checked()
    expect(page.locator("[data-loc-added]")).to_have_text("Room B added and ticked.")
    expect(page.locator("[data-loc-missing]")).to_be_hidden()


@pytest.mark.console_errors_ok("two rooms need confirmation (400), and one plan is aborted")
@pytest.mark.parametrize("placement", ["pending", "failed"])
def test_save_keeps_both_rooms_without_a_new_placement(host_page, smoke, context, placement):
    """Open and save a second tab, then submit the item while its new plan is unavailable."""
    page = host_page
    t = smoke.tournament
    first = room(t, "Room A")
    page.goto(
        f"/t/{t.slug}/team-events/new/?name=Quiz&kind=lunch"
        f"&tables={first.pk}&leagues={smoke.league.pk}"
    )
    expect(page.locator(".cal2-mini .cal2-prop")).to_be_visible()
    tab = set_up(page, context, "Room B")

    plan = "**/calendar/events/plan/"
    held = []
    page.route(plan, lambda route: route.abort() if placement == "failed" else held.append(route))
    with page.expect_request(plan):
        save(tab)
    if placement == "failed":
        expect(page.locator("[data-check-error]")).to_be_visible()

    page.get_by_role("button", name="Add calendar items").click()
    if held:
        held[0].continue_()
    # Holding two rooms needs confirmation. A stale single-room plan would skip it.
    page.get_by_role("button", name="Add anyway").click()
    page.wait_for_url(re.compile(r"/calendar/"))
    item = TeamEvent.objects.get(tournament=t, name="Quiz")
    assert set(item.fields.values_list("name", flat=True)) == {"Room A", "Room B"}


@pytest.mark.console_errors_ok("the first attempt to assign the new room is aborted")
def test_team_slots_need_a_new_assignment_after_adding_a_room(host_page, smoke, context):
    """Use a second tab and retry placement after the first request fails."""
    page = host_page
    t = smoke.tournament
    first = room(t, "Room A")
    page.goto(
        f"/t/{t.slug}/team-events/new/?name=Quiz&kind=briefing&when=per_team"
        f"&tables={first.pk}&leagues={smoke.league.pk}"
    )
    expect(page.locator(".cal2-mini .cal2-prop").first).to_be_visible()
    page.route("**/calendar/events/plan/", lambda route: route.abort(), times=1)
    save(set_up(page, context, "Room B"))
    expect(page.locator("[data-check-error]")).to_be_visible()

    add = page.get_by_role("button", name="Add calendar items")
    add.click()
    assert not TeamEvent.objects.filter(tournament=t).exists()
    page.get_by_role("button", name="Schedule the calendar items").click()
    expect(page.locator("[data-check-error]")).to_be_hidden()
    add.click()
    page.wait_for_url(re.compile(r"/calendar/"))
    items = TeamEvent.objects.filter(tournament=t)
    assert set(items.values_list("fields__name", flat=True)) == {"Room A", "Room B"}


def test_with_the_items_tab_gone_the_saved_page_links_back(host_page, smoke):
    page = host_page
    slug = smoke.tournament.slug
    back = f"/t/{slug}/team-events/new/"
    page.goto(f"/t/{slug}/fields/add/?sport=rooms&from=item&name=Room+B&next={back}")
    page.locator("[data-loc-save]").click()

    expect(page.get_by_role("heading", name="Room B is added")).to_be_visible()
    link = page.locator("[data-loc-back]")
    expect(link).to_have_text("Back to the calendar item")
    expect(link).to_have_attribute("href", back)
    assert Field.objects.filter(tournament=smoke.tournament, name="Room B").exists()
    link.click()
    expect(page).to_have_url(f"{page.url.split('/t/')[0]}{back}")


def test_with_the_item_page_loaded_again_the_setup_tab_stays_on_saved(host_page, smoke, context):
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/team-events/new/")
    tab = set_up(page, context, "Room B")
    page.reload()
    tab.locator("[data-loc-save]").click()

    expect(tab.get_by_role("heading", name="Room B is added")).to_be_visible()
    expect(tab.locator("[data-loc-back]")).to_be_visible()
    page.wait_for_timeout(300)  # time enough for an answer that must not close it
    assert not tab.is_closed()
    assert Field.objects.filter(tournament=smoke.tournament, name="Room B").exists()


def test_the_search_finds_a_stored_name_with_more_spaces(host_page, smoke):
    Field.objects.create(
        tournament=smoke.tournament, group=Field.Group.ROOM, name="Room  B", short_name="RB"
    )
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/team-events/new/")
    page.locator("[data-loc-chips]").get_by_role("button", name="+ add location").click()
    page.locator("[data-loc-pick] .pl-search").fill("Room B")
    expect(page.locator("[data-loc-pick] [data-pl-row]").filter(has_text="Room B")).to_be_visible()
    expect(page.locator("[data-loc-missing]")).to_be_hidden()


def test_a_room_saved_in_an_earlier_setup_tab_is_ticked_too(host_page, smoke, context):
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/team-events/new/")
    first = set_up(page, context, "Room B")
    page.bring_to_front()
    second = set_up(page, context, "Room C")
    pick = page.locator("[data-loc-pick]")

    save(first)
    room_b = Field.objects.get(tournament=smoke.tournament, name="Room B")
    expect(pick.locator(f'input[value="{room_b.pk}"]')).to_be_checked()
    expect(page.locator("[data-loc-added]")).to_have_text("Room B added and ticked.")

    save(second)
    room_c = Field.objects.get(tournament=smoke.tournament, name="Room C")
    expect(pick.locator(f'input[value="{room_c.pk}"]')).to_be_checked()
    expect(pick.locator(f'input[value="{room_b.pk}"]')).to_be_checked()


def test_the_small_calendar_shows_the_item_in_the_new_rooms_column(host_page, smoke, context):
    t = smoke.tournament
    tz = zoneinfo.ZoneInfo(t.timezone)
    start = datetime.datetime.combine(t.start_date, datetime.time(10), tzinfo=tz)
    item = TeamEvent.objects.create(
        tournament=t,
        name="Referee briefing",
        starts_at=start,
        ends_at=start + datetime.timedelta(minutes=30),
    )
    item.leagues.set([smoke.league])
    page = host_page
    page.goto(reverse("tournament:team_event_edit", kwargs={"slug": t.slug, "pk": item.pk}))
    mini = page.locator(".cal2-mini")
    expect(mini.locator(".cal2-lh.lane")).to_have_text("Calendar items")
    expect(page.locator("[data-edit-line]")).to_contain_text("no location")

    save(set_up(page, context, "Room B"))

    expect(mini.locator(".cal2-lh").filter(has_text="Room B")).to_be_visible()
    expect(mini.locator(".cal2-lh.lane")).to_have_count(0)
    expect(page.locator("[data-edit-line]")).to_contain_text("Room B")
