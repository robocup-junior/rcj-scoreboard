"""Browser checks for the hub's Checklists tab and the checklist editor (W3-C2)."""

from playwright.sync_api import expect

from inspection.checklists import seed_checklist
from inspection.models import ChecklistTemplate, LeagueInspection
from inspection.tests.factories import InspectionPointFactory


def _list(page, smoke):
    page.goto(f"/t/{smoke.tournament.slug}/inspection/checklists/?sport=soccer")


def _row(page, checklist):
    return page.locator(f'tr[data-checklist="{checklist.pk}"]')


def test_create_assign_and_remove_an_item(host_page, smoke):
    page = host_page
    LeagueInspection.objects.create(league=smoke.league, robots_per_team=1)
    base = seed_checklist(smoke.tournament, "infrared", "Base")
    point = InspectionPointFactory(league=smoke.league, checklist=base)
    _list(page, smoke)
    # New checklist card: a name, then the editor.
    page.fill('form[aria-label="New checklist"] input[name="name"]', "Regional")
    page.get_by_role("button", name="Create checklist").click()
    expect(page.locator("#checklist-name")).to_have_value("Regional")
    # One form: add a row, type in it, one Save.
    page.get_by_role("button", name="Add item").click()
    page.locator("[data-item-row]").last.locator('input[name$="-label"]').fill("Spare battery")
    page.get_by_role("button", name="Save").click()
    regional = ChecklistTemplate.objects.get(name="Regional")
    assert list(regional.items.values_list("label", flat=True)) == ["Spare battery"]
    # Assign opens the Setup tab with the assign box.
    _row(page, regional).get_by_role("link", name="Assign").click()
    expect(page.locator("[data-assign]")).to_be_visible()
    page.get_by_role("button", name="Assign", exact=True).click()
    point.refresh_from_db()
    assert point.checklist == regional

    # Removing an item hides its row at once; Save deletes it.
    count = base.items.count()
    page.goto(f"/t/{smoke.tournament.slug}/inspection/checklists/{base.pk}/?sport=soccer")
    rows = page.locator("[data-item-row]:visible")
    expect(rows).to_have_count(count)
    rows.first.get_by_role("button", name="Remove item").click()
    expect(rows).to_have_count(count - 1)
    page.get_by_role("button", name="Save").click()
    assert base.items.count() == count - 1
