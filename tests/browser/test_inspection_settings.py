"""Browser checks for the Inspection settings page (W3-C1, INSB); run via scripts/browser-tests.sh.

Two flows on one page: the drawn page (blocks, wordings, layout, wizard step) and the operations
(settings saved on change, add a point inline, change a checklist at once or after the red
confirmation, remove a point with and without records). What the server decides for each
operation is tested in soccer/tests/test_inspection_settings.py.
"""

import pytest
from playwright.sync_api import expect

from core.tests.factories import LeagueFactory, TeamFactory
from inspection.checklists import seed_checklist
from inspection.models import Inspection, InspectionPoint, LeagueInspection
from inspection.tests.factories import InspectionFactory, RobotFactory
from tests.browser.picklist import pick


@pytest.fixture
def world(smoke):
    """SE (inspected, two points), SIR (one point with 14 recorded inspections) and RSIM
    (a Rescue league with no point)."""
    t = smoke.tournament
    # No explicit `order`: the smoke league took one from the factory sequence, and a fixed
    # number could equal it (unique per tournament).
    se = LeagueFactory(tournament=t, abbrev="SE", name="Soccer Entry")
    sir = LeagueFactory(tournament=t, abbrev="SIR", name="Soccer Open")
    rsim = LeagueFactory(
        tournament=t, abbrev="RSIM", name="Rescue Simulation", league_type="rescue"
    )
    se_list = seed_checklist(t, "entry_sk", "SE checklist")
    sir_list = seed_checklist(t, "infrared", "SIR checklist")
    seed_checklist(t, "rescue_line", "Rescue Line checklist")
    infrared = seed_checklist(t, "infrared", "Infrared (regional)")
    profile_se = LeagueInspection.objects.create(league=se, robots_per_team=1)
    LeagueInspection.objects.create(league=sir, robots_per_team=2)
    InspectionPoint.objects.create(league=se, name="Check-in", moment="once", checklist=se_list)
    InspectionPoint.objects.create(
        league=se, name="Before each match", moment="before_each", checklist=se_list, order=1
    )
    point = InspectionPoint.objects.create(
        league=sir, name="Before each match", moment="before_each", checklist=sir_list
    )
    team = TeamFactory(league=sir)
    for number in range(1, 15):
        InspectionFactory(robot=RobotFactory(team=team, number=number), point=point)
    smoke.se, smoke.sir, smoke.rsim, smoke.point = se, sir, rsim, point
    smoke.checklists = {"se": se_list, "sir": sir_list, "infrared": infrared}
    smoke.profile_se = profile_se
    return smoke


def open_page(page, smoke):
    page.goto(f"/t/{smoke.tournament.slug}/inspection/setup/")


def block(page, abbrev):
    return page.locator(f"section#insp-{abbrev}")


def confirm_dialog(page):
    return page.locator(".rcj-dialog")


def test_the_page_as_drawn_wordings_layout_and_wizard_step(host_page, world):
    from core.setup import wizard

    wizard.enable(world.tournament)
    wizard.go(world.tournament, wizard.Position("inspect"))
    page = host_page
    open_page(page, world)
    # The wizard step is this page.
    expect(page.locator("[data-wizard-bar]")).to_be_visible()
    # One block per league with the drawn table.
    expect(page.locator("h1")).to_have_text("Inspection")
    expect(page.locator('section[id^="insp-"]')).to_have_count(4)
    for abbrev in ("SMK", "SE", "SIR", "RSIM"):
        expect(block(page, abbrev)).to_have_count(1)
    se = block(page, "SE")
    expect(se.locator("thead th")).to_have_text(["Point", "When", "Checklist", "Actions"])
    expect(se.locator("tbody tr")).to_have_count(2)
    expect(se.locator('input[name="robots__SE"]')).to_have_value("1")
    expect(se.locator("tbody tr").first.locator("td").nth(1)).to_have_text("once")
    expect(se.locator("tbody tr").nth(1).locator("td").nth(1)).to_have_text("before each match")
    expect(block(page, "RSIM")).to_contain_text("No inspection points.")
    expect(block(page, "RSIM").locator('input[name^="robots__"]')).to_have_count(0)
    # Universal: Rescue has the same add button.
    expect(block(page, "RSIM").locator("summary")).to_have_text("+ Add inspection point")
    # IN-014: at laptop width the league settings do not share a row with the league's name.
    sir = block(page, "SIR")
    title = sir.locator(".panel-title").bounding_box()
    field = sir.locator('input[name="robots__SIR"]').bounding_box()
    assert field["y"] >= title["y"] + title["height"]
    # The When wordings and every sport's checklists, the league's sport first.
    se.locator("summary").click()
    expect(se.locator('[id^="add-moment-"] label')).to_have_text(
        ["once", "every tournament day", "before each match"]
    )
    select = se.locator('[id^="add-checklist-"]')
    expect(select.locator("[data-pl-head] .pl-title")).to_have_text(["Soccer", "Rescue"])
    texts = select.locator("label").all_text_contents()
    assert any("SE checklist" in text for text in texts)
    assert "Rescue Line checklist" in texts[-1]


def _saved(page):
    return page.expect_response(lambda r: r.request.method == "POST")


def test_the_operations_save_on_change_add_change_checklist_and_remove(host_page, world):
    page = host_page
    open_page(page, world)

    # Robots per team: checked and saved on change.
    field = block(page, "SE").locator('input[name="robots__SE"]')
    field.fill("11")
    with _saved(page):
        field.blur()
    expect(page.get_by_text("Not saved: robots per team must be 1 to 10")).to_be_visible()
    assert LeagueInspection.objects.get(league=world.se).robots_per_team == 1
    field = block(page, "SE").locator('input[name="robots__SE"]')
    field.fill("3")
    with _saved(page):
        field.blur()
    expect(page.get_by_text("Saved SE.")).to_be_visible()
    assert LeagueInspection.objects.get(league=world.se).robots_per_team == 3

    # Missing inspection saves on change.
    with _saved(page):
        block(page, "SE").locator('input[name="on_missing__SE"][value="warn"]').check()
    assert LeagueInspection.objects.get(league=world.se).on_missing == "warn"

    # Cancel in the add row closes it and adds nothing.
    se = block(page, "SE")
    se.locator("summary").click()
    se.get_by_role("link", name="Cancel").click()
    assert InspectionPoint.objects.filter(league=world.se).count() == 2
    expect(block(page, "SE").locator("details")).not_to_have_attribute("open", "")

    # Add a point inline: errors keep the row open, a new point becomes the last row.
    se = block(page, "SE")
    se.locator("summary").click()
    row = se.locator("form[data-add-point]")
    expect(row.locator('input[name="name"]')).to_have_attribute(
        "placeholder", "Name, e.g. After repairs"
    )
    row.get_by_role("button", name="Add").click()
    expect(block(page, "SE").locator("[data-add-error]")).to_have_text("Give the point a name.")
    expect(block(page, "SE").locator("details")).to_have_attribute("open", "")
    se = block(page, "SE")
    se.locator('input[name="name"]').fill("Check-in")
    se.get_by_role("button", name="Add").click()
    expect(block(page, "SE").locator("[data-add-error]")).to_have_text(
        "SE already has a point called Check-in."
    )
    se = block(page, "SE")
    se.locator('input[name="name"]').fill("After repairs")
    pick(se.locator('[id^="add-moment-"]'), value="once")
    pick(se.locator('[id^="add-checklist-"]'), "SE checklist")
    se.get_by_role("button", name="Add").click()
    rows = block(page, "SE").locator("tbody tr")
    expect(rows).to_have_count(3)
    expect(rows.last.locator("td").first).to_have_text("After repairs")
    assert InspectionPoint.objects.filter(league=world.se, name="After repairs").exists()

    # Change a checklist without records at once.
    pick(block(page, "SE").locator("tbody tr").first, "Infrared (regional)")
    expect(
        block(page, "SE").locator("tbody tr").first.locator('input[type="radio"]:checked')
    ).to_have_value(str(world.checklists["infrared"].pk))
    expect(page.locator('[data-confirm="change"]')).to_have_count(0)
    point = InspectionPoint.objects.get(league=world.se, name="Check-in")
    assert point.checklist == world.checklists["infrared"]

    # With records it asks in red; Cancel changes nothing, confirming keeps the records.
    pick(block(page, "SIR").locator("tbody tr").first, "Infrared (regional)")
    red = block(page, "SIR").locator('[data-confirm="change"]')
    expect(red).to_contain_text(
        "SIR · Before each match has 14 inspections recorded against SIR checklist."
    )
    expect(red).to_contain_text("They stay as recorded. New inspections use Infrared (regional).")
    expect(red.get_by_role("button", name="Change checklist")).to_have_class(
        "btn btn-danger btn-sm"
    )
    red.get_by_role("link", name="Cancel").click()
    expect(page.locator('[data-confirm="change"]')).to_have_count(0)
    world.point.refresh_from_db()
    assert world.point.checklist == world.checklists["sir"]
    pick(block(page, "SIR").locator("tbody tr").first, "Infrared (regional)")
    block(page, "SIR").locator('[data-confirm="change"]').get_by_role(
        "button", name="Change checklist"
    ).click()
    expect(page.locator('[data-confirm="change"]')).to_have_count(0)
    world.point.refresh_from_db()
    assert world.point.checklist == world.checklists["infrared"]
    assert Inspection.objects.filter(point=world.point).count() == 14

    # Remove a point without records: asks, then removes at once.
    row = block(page, "SE").locator("tbody tr").first
    row.get_by_role("button", name="Remove").click()
    expect(confirm_dialog(page)).to_contain_text("This will disable Check-in (SE). Are you sure?")
    confirm_dialog(page).get_by_role("button", name="Cancel").click()
    assert InspectionPoint.objects.filter(league=world.se, name="Check-in").exists()
    row.get_by_role("button", name="Remove").click()
    confirm_dialog(page).get_by_role("button", name="Remove inspection point").click()
    expect(block(page, "SE").locator("tbody tr")).to_have_count(2)
    assert not InspectionPoint.objects.filter(league=world.se, name="Check-in").exists()

    # Remove a point with records: asks, keeps the records.
    row = block(page, "SIR").locator("tbody tr").first
    row.get_by_role("button", name="Remove").click()
    expect(confirm_dialog(page)).to_contain_text(
        "This will disable Before each match (SIR). Are you sure?"
    )
    confirm_dialog(page).get_by_role("button", name="Cancel").click()
    assert InspectionPoint.objects.get(pk=world.point.pk).active
    row.get_by_role("button", name="Remove").click()
    confirm_dialog(page).get_by_role("button", name="Remove inspection point").click()
    expect(block(page, "SIR").locator("tbody tr")).to_have_count(0)
    expect(block(page, "SIR")).to_contain_text("No inspection points.")
    assert InspectionPoint.objects.get(pk=world.point.pk).active is False
    assert Inspection.objects.filter(point=world.point).count() == 14
