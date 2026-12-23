"""Browser checks for the Inspection settings page (W3-C1, INSB); run via scripts/browser-tests.sh.

One flow on the page: the wizard step and layout, then the operations whose trigger is JS
(a setting saved on change, add a point inline, change a checklist after the red
confirmation, remove a point). What the server decides for each operation is tested in
soccer/tests/test_inspection_settings.py.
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
    """SE (inspected, two points), SIR (one point with 2 recorded inspections) and RSIM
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
    for number in range(1, 3):
        InspectionFactory(robot=RobotFactory(team=team, number=number), point=point)
    smoke.se, smoke.sir, smoke.rsim, smoke.point = se, sir, rsim, point
    smoke.checklists = {"se": se_list, "sir": sir_list, "infrared": infrared}
    smoke.profile_se = profile_se
    return smoke


def open_page(page, smoke):
    page.goto(f"/t/{smoke.tournament.slug}/inspection/setup/")


def block(page, abbrev):
    return page.locator(f"section#insp-{abbrev}")


def _saved(page):
    return page.expect_response(lambda r: r.request.method == "POST")


def test_the_page_as_drawn_and_its_operations_save_add_change_checklist_and_remove(
    host_page, world
):
    from core.setup import wizard

    wizard.enable(world.tournament)
    wizard.go(world.tournament, wizard.Position("inspect"))
    page = host_page
    open_page(page, world)
    # The wizard step is this page, with one block per league.
    expect(page.locator("[data-wizard-bar]")).to_be_visible()
    for abbrev in ("SMK", "SE", "SIR", "RSIM"):
        expect(block(page, abbrev)).to_have_count(1)
    # IN-014: at laptop width the league settings do not share a row with the league's name.
    sir = block(page, "SIR")
    title = sir.locator(".panel-title").bounding_box()
    field = sir.locator('input[name="robots__SIR"]').bounding_box()
    assert field["y"] >= title["y"] + title["height"]

    # Robots per team: saved on change (the 1 to 10 rule is TestRobotsPerTeam at view level).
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

    # Add a point inline: an empty name or a taken one keeps the row open, a new point becomes
    # the last row.
    se = block(page, "SE")
    se.locator("summary").click()
    se.locator("form[data-add-point]").get_by_role("button", name="Add").click()
    expect(block(page, "SE").locator("[data-add-error]")).to_have_text("Give the point a name.")
    expect(block(page, "SE").locator("details")).to_have_attribute("open", "")
    se = block(page, "SE")
    se.locator('input[name="name"]').fill("Check-in")
    se.get_by_role("button", name="Add").click()
    expect(block(page, "SE").locator("[data-add-error]")).to_have_text(
        "SE already has a point called Check-in."
    )
    expect(block(page, "SE").locator("details")).to_have_attribute("open", "")
    se = block(page, "SE")
    se.locator('input[name="name"]').fill("After repairs")
    pick(se.locator('[id^="add-moment-"]'), value="once")
    pick(se.locator('[id^="add-checklist-"]'), "SE checklist")
    se.get_by_role("button", name="Add").click()
    rows = block(page, "SE").locator("tbody tr")
    expect(rows).to_have_count(3)
    expect(rows.last.locator("td").first).to_have_text("After repairs")
    assert InspectionPoint.objects.filter(league=world.se, name="After repairs").exists()

    # Changing a checklist with records asks in red; confirming applies it (the pick submits).
    pick(block(page, "SIR").locator("tbody tr").first, "Infrared (regional)")
    red = block(page, "SIR").locator('[data-confirm="change"]')
    red.get_by_role("button", name="Change checklist").click()
    expect(page.locator('[data-confirm="change"]')).to_have_count(0)
    world.point.refresh_from_db()
    assert world.point.checklist == world.checklists["infrared"]
    assert Inspection.objects.filter(point=world.point).count() == 2

    # Remove asks first; a point with records is switched off and keeps them.
    page.wait_for_function("!!window.rcjConfirm")
    row = block(page, "SIR").locator(f'tr[data-point="{world.point.pk}"]')
    row.get_by_role("button", name="Remove").click()
    dialog = page.locator(".rcj-dialog")
    expect(dialog).to_contain_text("This will disable Before each match (SIR). Are you sure?")
    with _saved(page):
        dialog.get_by_role("button", name="Remove inspection point").click()
    expect(row).to_have_count(0)
    world.point.refresh_from_db()
    assert not world.point.active
    assert Inspection.objects.filter(point=world.point).count() == 2
