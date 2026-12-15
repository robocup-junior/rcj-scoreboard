"""A location the calendar item's search does not find is set up in a new tab (#714): Save
there ticks it on the item and closes the tab; with the item's tab gone the page says Saved
and links back."""

from playwright.sync_api import expect

from core.models import Field


def test_a_new_room_set_up_in_another_tab_is_ticked_on_the_item(host_page, smoke, context):
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/team-events/new/")
    pick = page.locator("[data-loc-pick]")
    page.locator("[data-loc-chips]").get_by_role("button", name="+ add location").click()
    pick.locator(".pl-search").fill("Room B")
    missing = page.locator("[data-loc-missing]")
    expect(missing).to_contain_text("No location called “Room B”.")

    with context.expect_page() as opened:
        missing.locator("[data-loc-setup]").click()
    tab = opened.value
    tab.wait_for_load_state()
    expect(tab.locator("[data-loc-from-item]")).to_be_visible()
    expect(tab.locator("[data-loc-prefix]")).to_have_value("Room B")
    with tab.expect_event("close"):
        tab.locator("[data-loc-save]").click()

    room = Field.objects.get(tournament=smoke.tournament, name="Room B")
    assert room.group == Field.Group.ROOM
    expect(pick.locator(f'input[value="{room.pk}"]')).to_be_checked()
    expect(page.locator("[data-loc-added]")).to_have_text("Room B added and ticked.")
    expect(missing).to_be_hidden()


def test_with_the_items_tab_gone_the_saved_page_links_back(host_page, smoke):
    page = host_page
    slug = smoke.tournament.slug
    back = f"/t/{slug}/team-events/new/"
    page.goto(f"/t/{slug}/fields/add/?sport=rooms&from=item&name=Room+B&next={back}")
    page.locator("[data-loc-save]").click()

    expect(page.get_by_role("heading", name="Room B is added")).to_be_visible()
    link = page.locator("[data-loc-back]")
    expect(link).to_have_text("Back to Add calendar items")
    expect(link).to_have_attribute("href", back)
    assert Field.objects.filter(tournament=smoke.tournament, name="Room B").exists()
    link.click()
    expect(page).to_have_url(f"{page.url.split('/t/')[0]}{back}")
