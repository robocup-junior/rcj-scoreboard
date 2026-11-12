"""Browser checks for checklist management (W3-C2)."""

from playwright.sync_api import expect

from soccer.inspection_checklists import seed_checklist
from soccer.models import Inspection, InspectionChecklist, InspectionPoint, LeagueInspectionProfile
from soccer.tests.factories import InspectionPointFactory


def _list(page, smoke):
    page.goto(f"/t/{smoke.tournament.slug}/inspection/checklists/")


def test_create_from_template_copy_edit_and_assign(host_page, smoke):
    page = host_page
    LeagueInspectionProfile.objects.create(league=smoke.league, robots_per_team=1)
    base = seed_checklist(smoke.tournament, "infrared", "Base")
    point = InspectionPointFactory(league=smoke.league, checklist=base)
    _list(page, smoke)
    page.get_by_text("Create new checklist").click()
    page.get_by_text("From a template").click()
    page.fill('input[name="name"]', "Regional")
    page.get_by_role("button", name="Create checklist").click()
    expect(page.locator("h1")).to_have_text("Regional")
    page.fill('form[data-add-item] input[name="label"]', "Spare battery")
    page.get_by_role("button", name="Add item").click()
    expect(page.locator('input[name="label"][value="Spare battery"]')).to_have_count(1)
    _list(page, smoke)
    page.locator("tr[data-checklist] >> text=Base").locator("..").get_by_role(
        "button", name="Copy"
    ).click()
    expect(page.get_by_role("cell", name="Base (copy)", exact=True)).to_be_visible()
    regional = InspectionChecklist.objects.get(name="Regional")
    page.locator(f'tr[data-checklist="{regional.pk}"]').get_by_text("Assign this checklist").click()
    expect(page.locator("[data-assign]")).to_be_visible()
    page.get_by_role("button", name="Assign").click()
    point.refresh_from_db()
    assert point.checklist == regional


def test_versions_v1_then_v2_and_old_record_keeps_v1(host_page, smoke):
    from core.tests.factories import TeamFactory

    page = host_page
    LeagueInspectionProfile.objects.create(league=smoke.league, robots_per_team=1)
    c = seed_checklist(smoke.tournament, "rescue", "Rescue checklist")
    InspectionPointFactory(league=smoke.league, checklist=c)
    team = TeamFactory(league=smoke.league)
    base = f"/t/{smoke.tournament.slug}/leagues/{smoke.league.abbrev}/inspection/teams/{team.pk}/robots/1/"
    page.goto(base)
    page.select_option('select[name="result"]', "pass")
    page.get_by_role("button", name="Save").first.click()
    assert Inspection.objects.get().checklist_version.number == 1
    page.goto(f"/t/{smoke.tournament.slug}/inspection/checklists/{c.pk}/")
    page.fill('form[data-add-item] input[name="label"]', "Extra")
    page.get_by_role("button", name="Add item").click()
    team2 = TeamFactory(league=smoke.league)
    page.goto(base.replace(f"/{team.pk}/", f"/{team2.pk}/"))
    page.select_option('select[name="result"]', "pass")
    page.get_by_role("button", name="Save").first.click()
    assert sorted(Inspection.objects.values_list("checklist_version__number", flat=True)) == [1, 2]


def test_delete_with_replacement(host_page, smoke):
    page = host_page
    old = seed_checklist(smoke.tournament, "infrared", "Old")
    seed_checklist(smoke.tournament, "vision", "New")
    LeagueInspectionProfile.objects.create(league=smoke.league)
    point = InspectionPointFactory(league=smoke.league, checklist=old)
    _list(page, smoke)
    page.locator(f'tr[data-checklist="{old.pk}"]').get_by_text("Delete").click()
    expect(page.locator("[data-delete-dialog]")).to_contain_text('Delete "Old"?')
    page.select_option('select[name="replacement"]', label="New")
    page.get_by_role("button", name="Delete and switch 1 league").click()
    point.refresh_from_db()
    assert point.checklist.name == "New"
    assert InspectionPoint.objects.count() == 1
