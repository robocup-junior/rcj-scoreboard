"""Browser checks for the hub's Checklists tab and the checklist editor (W3-C2)."""

import re

from playwright.sync_api import expect

from inspection.checklists import seed_checklist
from inspection.models import ChecklistTemplate, Inspection, LeagueInspection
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


def test_photo_slot_rows_add_move_and_remove_with_the_one_save(host_page, smoke):
    page = host_page
    checklist = seed_checklist(smoke.tournament, "infrared", "Editable")
    assert [s["label"] for s in checklist.photo_slots] == ["Top", "Front", "Bottom"]
    page.goto(f"/t/{smoke.tournament.slug}/inspection/checklists/{checklist.pk}/?sport=soccer")
    rows = page.locator("[data-slot-row]:visible")
    expect(rows).to_have_count(3)
    rows.nth(2).get_by_role("button", name="Move photo up").click()
    rows.first.get_by_role("button", name="Remove photo").click()
    expect(rows).to_have_count(2)
    page.get_by_role("button", name="Add robot photo").click()
    rows.last.locator('input[name$="-label"]').fill("Left side")
    page.get_by_label("Team photo").uncheck()
    page.get_by_role("button", name="Save").click()
    checklist.refresh_from_db()
    assert [(s["key"], s["label"]) for s in checklist.photo_slots] == [
        ("bottom", "Bottom"),
        ("front", "Front"),
        ("left-side", "Left side"),
    ]
    assert checklist.team_photo is False


def test_versions_v1_then_v2_and_old_record_keeps_v1(host_page, smoke):
    from core.tests.factories import TeamFactory

    page = host_page
    LeagueInspection.objects.create(league=smoke.league, robots_per_team=1)
    c = seed_checklist(smoke.tournament, "rescue_line", "Rescue checklist")
    c.photo_slots = []  # the version test is not about photos
    c.save(update_fields=["photo_slots"])
    InspectionPointFactory(league=smoke.league, checklist=c)
    team = TeamFactory(league=smoke.league)
    base = f"/t/{smoke.tournament.slug}/inspection/teams/{{}}/?robot=1&new=1"
    page.goto(base.format(team.pk))
    page.select_option('select[name="result"]', "pass")
    page.get_by_role("button", name="Save").click()
    page.wait_for_url("**saved=1")
    assert Inspection.objects.get().checklist_version.number == 1
    page.goto(f"/t/{smoke.tournament.slug}/inspection/checklists/{c.pk}/")
    page.get_by_role("button", name="Add item").click()
    page.locator("[data-item-row]").last.locator('input[name$="-label"]').fill("Extra")
    page.get_by_role("button", name="Save").click()
    team2 = TeamFactory(league=smoke.league)
    page.goto(base.format(team2.pk))
    page.select_option('select[name="result"]', "pass")
    page.get_by_role("button", name="Save").click()
    page.wait_for_url("**saved=1")
    assert sorted(Inspection.objects.values_list("checklist_version__number", flat=True)) == [1, 2]


def test_an_in_use_checklist_points_to_the_setup_tab(host_page, smoke):
    page = host_page
    old = seed_checklist(smoke.tournament, "infrared", "Old")
    LeagueInspection.objects.create(league=smoke.league)
    InspectionPointFactory(league=smoke.league, checklist=old)
    _list(page, smoke)
    row = _row(page, old)
    expect(row.get_by_role("button", name="Delete")).to_be_disabled()
    expect(row).to_contain_text("change it on the Setup tab")
    row.get_by_role("link", name="Setup tab").click()
    expect(page).to_have_url(re.compile(r"/inspection/setup/\?sport=soccer"))


def test_an_unused_checklist_is_deleted_after_the_dialog(host_page, smoke):
    page = host_page
    unused = seed_checklist(smoke.tournament, "infrared", "Spare")
    _list(page, smoke)
    _row(page, unused).get_by_role("button", name="Delete").click()
    page.locator(".rcj-dialog").get_by_role("button", name="Delete the checklist").click()
    expect(_row(page, unused)).to_have_count(0)
    unused.refresh_from_db()
    assert unused.archived
