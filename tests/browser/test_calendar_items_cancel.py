"""W3-A17: Cancel, Reinstate and Delete a calendar item from its edit page (CALITEM.md)."""

import datetime
import zoneinfo

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from core.fields.locations import room
from core.models import TeamEvent
from tests.browser.picklist import pick

pytestmark = pytest.mark.ledger("GAP-team_event_cancel", "GAP-team_event_delete", "DW7-L58")


@pytest.fixture
def item(smoke):
    t = smoke.tournament
    tz = zoneinfo.ZoneInfo(t.timezone)
    start = datetime.datetime.combine(t.start_date, datetime.time(10), tzinfo=tz)
    ev = TeamEvent.objects.create(
        tournament=t,
        name="Opening ceremony",
        starts_at=start,
        ends_at=start + datetime.timedelta(minutes=30),
    )
    ev.fields.set([room(t, "Main hall")])
    ev.leagues.set([smoke.league])
    return ev


def edit(page, smoke, item):
    page.goto(
        reverse("tournament:team_event_edit", kwargs={"slug": smoke.tournament.slug, "pk": item.pk})
    )
    page.wait_for_function("window.rcj && rcj.dialog")


def test_ck_calitem_01_05_cancel_then_reinstate(host_page, smoke, item, screenshot):
    page = host_page
    edit(page, smoke, item)
    assert page.locator('[name="status"]').count() == 0  # CK-CALITEM-20
    expect(page.get_by_role("button", name="Reinstate the calendar item")).to_be_hidden()
    page.get_by_role("link", name="Cancel the calendar item").click()
    dialog = page.locator(".rcj-dialog")
    expect(dialog).to_contain_text("You can reinstate it on this page.")
    expect(dialog).to_contain_text("stays on the calendar")
    screenshot("CK-CALITEM-02", dialog)
    dialog.locator('[data-rcj="action"]').click()
    reinstate = page.get_by_role("button", name="Reinstate the calendar item")
    expect(reinstate).to_be_visible()
    expect(reinstate).to_be_focused()
    item.refresh_from_db()
    assert item.status == "cancelled"
    reinstate.click()
    expect(dialog).to_contain_text("scheduled again")
    dialog.locator('[data-rcj="action"]').click()
    expect(page.get_by_role("link", name="Cancel the calendar item")).to_be_visible()
    item.refresh_from_db()
    assert item.status == "scheduled"


def test_the_status_line_follows_the_server_after_each_command(host_page, smoke, item):
    """A published item: Cancel and Reinstate each swap in the server's status line in place
    (its state, the Cancelled marker), without a reload."""
    from core.publish import state as publish_state
    from core.team_events.writes import publish_events

    publish_events(smoke.tournament, [item])
    page = host_page
    edit(page, smoke, item)
    page.evaluate("window.__noReload = true")
    line = page.locator("[data-status-line]")
    dialog = page.locator(".rcj-dialog")

    page.get_by_role("link", name="Cancel the calendar item").click()
    dialog.locator('[data-rcj="action"]').click()
    expect(page.get_by_role("button", name="Reinstate the calendar item")).to_be_visible()
    item.refresh_from_db()
    assert item.status == "cancelled"
    expect(line).to_have_attribute("data-state", publish_state.state(item))
    expect(line.locator("[data-status-cancelled]")).to_be_visible()

    page.get_by_role("button", name="Reinstate the calendar item").click()
    dialog.locator('[data-rcj="action"]').click()
    expect(page.get_by_role("link", name="Cancel the calendar item")).to_be_visible()
    item.refresh_from_db()
    assert item.status == "scheduled"
    expect(line).to_have_attribute("data-state", publish_state.state(item))
    expect(line.locator("[data-status-cancelled]")).to_be_hidden()
    assert page.evaluate("window.__noReload") is True


def test_ck_calitem_07_escape_and_red_delete_enter_only_closes(host_page, smoke, item):
    page = host_page
    edit(page, smoke, item)
    page.get_by_role("link", name="Delete the calendar item").click()
    dialog = page.locator(".rcj-dialog")
    expect(dialog.locator('[data-rcj="action"]')).to_have_class("btn btn-danger")
    expect(dialog.locator('[data-rcj="cancel"]')).to_be_focused()
    page.keyboard.press("Enter")
    expect(dialog).to_have_count(0)
    assert TeamEvent.objects.filter(pk=item.pk).exists()
    page.get_by_role("link", name="Cancel the calendar item").click()
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    item.refresh_from_db()
    assert item.status == "scheduled"


def test_ck_calitem_06_delete_removes_it_and_returns_to_the_calendar(host_page, smoke, item):
    page = host_page
    edit(page, smoke, item)
    page.get_by_role("link", name="Delete the calendar item").click()
    page.locator('.rcj-dialog [data-rcj="action"]').click()
    page.wait_for_url("**/calendar/**")
    assert not TeamEvent.objects.filter(pk=item.pk).exists()


def test_ck_calitem_10_11_cancelled_item_is_faded_in_grid_and_list(
    host_page, smoke, item, screenshot
):
    item.status = "cancelled"
    item.save()
    page = host_page
    slug = smoke.tournament.slug
    page.goto(f"/t/{slug}/calendar/?view=list")
    row = page.locator(".cal2-row.is-cancelled")
    expect(row).to_contain_text("Cancelled")
    screenshot("CK-CALITEM-11", row)
    page.locator('[data-view-btn="calendar"]').click()
    card = page.locator(f'.cal2-ev[data-key="event:{item.pk}"]')
    expect(card).to_contain_text("Cancelled")
    assert card.get_attribute("draggable") != "true"
    assert float(card.evaluate("e => getComputedStyle(e).opacity")) < 1
    screenshot("CK-CALITEM-10", card)
    pick(page.locator("[data-day-select]"), value="tour")
    expect(card).to_contain_text("Cancelled")
    card.dblclick()
    page.wait_for_url(f"**/team-events/{item.pk}/edit/**")
    expect(page.get_by_role("button", name="Reinstate the calendar item")).to_be_visible()


def test_ck_calitem_22_no_javascript_fallback_posts_to_the_old_url(host_page, smoke, item):
    page = host_page
    slug = smoke.tournament.slug
    r = page.request.get(f"/t/{slug}/team-events/{item.pk}/cancel/")
    assert r.status == 200 and "Cancel the calendar item" in r.text()


def test_a_stale_cancel_keeps_what_is_typed_and_updates_the_page_in_place(host_page, smoke, item):
    """RA-S2: someone else saved the item; Cancel answers stale. The page explains, applies the
    new state and does not reload, so the typed name in the form above stays."""
    page = host_page
    edit(page, smoke, item)
    name = page.locator('input[name="name"]')
    name.fill("My typed name")
    other = TeamEvent.objects.get(pk=item.pk)
    other.staff = "Changed elsewhere"
    other.save()
    page.evaluate("window.__noReload = true")
    page.get_by_role("link", name="Cancel the calendar item").click()
    dialog = page.locator(".rcj-dialog")
    dialog.locator('[data-rcj="action"]').click()
    expect(dialog).to_contain_text("Nothing was saved")
    with page.expect_popup() as popup:
        dialog.get_by_role("link", name="Open latest version in a new tab").click()
    expect(popup.value.locator('input[name="name"]')).to_have_value(item.name)
    popup.value.close()
    dialog.locator('[data-rcj="action"]').click()
    expect(dialog).to_have_count(0)
    assert page.evaluate("window.__noReload") is True  # the page was not reloaded
    expect(name).to_have_value("My typed name")
    # the browser logs the 409 itself; anything else would still fail the test
    assert page.console_errors == [
        "Failed to load resource: the server responded with a status of 409 (Conflict)"
    ]
    page.console_errors.clear()
    item.refresh_from_db()
    assert item.status == "scheduled"
    # the new token is in place: the same click now works
    page.get_by_role("link", name="Cancel the calendar item").click()
    dialog.locator('[data-rcj="action"]').click()
    expect(page.get_by_role("button", name="Reinstate the calendar item")).to_be_visible()
    item.refresh_from_db()
    assert item.status == "cancelled"
