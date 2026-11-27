"""Browser checks for the hub's Checklists tab and the checklist editor (W3-C2)."""

from playwright.sync_api import expect

from inspection.checklists import seed_checklist
from inspection.models import ChecklistTemplate, LeagueInspection
from inspection.tests.factories import InspectionPointFactory


def _list(page, smoke):
    page.goto(f"/t/{smoke.tournament.slug}/inspection/checklists/?sport=soccer")


def _row(page, checklist):
    return page.locator(f'tr[data-checklist="{checklist.pk}"]')


def test_create_copy_edit_and_assign(host_page, smoke):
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
    # Copy from the list.
    _row(page, base).get_by_role("button", name="Copy").click()
    expect(page.get_by_role("cell", name="Base (copy)")).to_be_visible()
    # Assign opens the Setup tab with the assign box.
    _row(page, regional).get_by_role("link", name="Assign").click()
    expect(page.locator("[data-assign]")).to_be_visible()
    page.get_by_role("button", name="Assign", exact=True).click()
    point.refresh_from_db()
    assert point.checklist == regional


def test_remove_hides_the_row_and_cancel_keeps_it(host_page, smoke):
    page = host_page
    checklist = seed_checklist(smoke.tournament, "infrared", "Editable")
    count = checklist.items.count()
    page.goto(f"/t/{smoke.tournament.slug}/inspection/checklists/{checklist.pk}/?sport=soccer")
    rows = page.locator("[data-item-row]:visible")
    expect(rows).to_have_count(count)
    rows.first.get_by_role("button", name="Remove item").click()
    expect(rows).to_have_count(count - 1)
    page.get_by_role("link", name="Cancel").click()
    assert checklist.items.count() == count
    page.goto(f"/t/{smoke.tournament.slug}/inspection/checklists/{checklist.pk}/?sport=soccer")
    page.locator("[data-item-row]").first.get_by_role("button", name="Remove item").click()
    page.get_by_role("button", name="Save").click()
    assert checklist.items.count() == count - 1


def test_an_unused_checklist_is_deleted_after_the_dialog(host_page, smoke):
    page = host_page
    unused = seed_checklist(smoke.tournament, "infrared", "Spare")
    _list(page, smoke)
    _row(page, unused).get_by_role("button", name="Delete").click()
    page.locator(".rcj-dialog").get_by_role("button", name="Delete the checklist").click()
    expect(_row(page, unused)).to_have_count(0)
    unused.refresh_from_db()
    assert unused.archived
