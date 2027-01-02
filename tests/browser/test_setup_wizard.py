"""Browser checks for the setup pages (checklist SETUP3.md), the JS and layout that a view test
cannot see: default / changed markers on the setup options (SW3-1, WZ-06), the volunteer switches
and the setup checklist that are not there (WZ-08, VA-05, SETUP-6, WZ-05), the days between the
dates fading (WZ-06), the tie-break layout (LF-04), the add-league form that asks what it plays,
and the breaks panel (WZ-01, WZ-02, TP-13): one stage each, on shared pages."""

import pytest
from playwright.sync_api import expect

from core.league_catalog import BY_KEY
from core.setup import wizard
from core.tests.factories import LeagueFactory
from tests.browser.conftest import open_picklist
from tests.browser.picklist import pick


def _at_step(tournament, key):
    wizard.enable(tournament, steps={"basics": wizard.DONE})
    wizard.go(tournament, wizard.Position(key))


@pytest.mark.ledger(
    "WZ-06",
    "SW3-1",
    "WZ-08",
    "VA-05",
    "SETUP-6",
    "WZ-05",
    "LF-04",
    "DW7-L36",
    "WZ-01",
    "WZ-02",
    "TP-13",
    "DW7-L40",
)
def test_ck_setup3_16_17_45_63_65_68_90_setup_pages_markers_checklist_dates_breaks_and_leagues(
    host_page, smoke, screenshot
):
    host_page.goto(f"/t/{smoke.tournament.slug}/edit/")
    section = host_page.locator("[data-setup-options]")
    # CK-SETUP3-17: the volunteer switches are not in the setup options.
    for text in ("join link", "volunteer application", "accept or decline"):
        expect(section.get_by_text(text)).to_have_count(0)
    titles = section.locator("[data-opt-group] .pl-title")
    assert titles.all_inner_texts()[:3] == ["Rescue", "OnStage", "Soccer"]
    # CK-SETUP3-90: no "Hide the setup checklist" on Edit.
    expect(host_page.get_by_text("Hide the setup checklist")).to_have_count(0)
    # CK-SETUP3-16 to 22: default / changed markers.
    public = section.locator("[data-opt]").filter(has_text="Public")
    expect(public.locator("[data-opt-chip]")).to_have_text("default: off")
    public.locator('input[type="checkbox"]').check()
    expect(public.locator("[data-opt-chip]")).to_contain_text("changed")
    # a role: unticking one marks it changed
    roles = section.locator("[data-opt-group]")
    open_picklist(roles)
    first_role = roles.locator("[data-pl-row]").first
    first_role.locator('input[type="checkbox"]').uncheck()
    expect(first_role).to_have_attribute("data-chip", "changed")
    screenshot("CK-SETUP3-19", section)
    # and back: ticking the role again marks it default, unticking Public likewise
    first_role.locator('input[type="checkbox"]').check()
    expect(first_role).to_have_attribute("data-chip", "default")
    # The open list covers the Public box and no scroll position clears both it and the sticky
    # header: a click on Public landed only in the frame after a scroll, before the list moved.
    host_page.keyboard.press("Escape")
    expect(roles.locator("[data-pl-pop-panel]")).to_be_hidden()
    public.locator('input[type="checkbox"]').uncheck()
    expect(public.locator("[data-opt-chip]")).to_have_text("default: off")

    # CK-SETUP3-45: the days between the first and last day are a faded accent.
    host_page.locator('input[data-date-range="start"]').fill("2027-03-05")
    host_page.locator('input[data-date-range="end"]').fill("2027-03-09")
    host_page.locator('input[data-date-range="end"]').dispatch_event("change")
    _assert_days_between_are_a_faded_accent(host_page)

    # CK-SETUP3-90: no setup checklist panel or toggle on the dashboard (wizard off).
    host_page.goto(f"/t/{smoke.tournament.slug}/")
    expect(host_page.get_by_text("Get set up")).to_have_count(0)
    expect(host_page.get_by_role("button", name="Show the setup checklist")).to_have_count(0)

    host_page.goto(f"/t/{smoke.tournament.slug}/leagues/{smoke.league.abbrev}/edit/")
    # CK-SETUP3-68: the order box is on the left, the available box a little lower.
    chosen = host_page.locator(".tiebreak-chosen")
    available = host_page.locator(".tiebreak-available")
    expect(chosen).to_be_visible()
    a, b = chosen.bounding_box(), available.bounding_box()
    assert a["x"] < b["x"]
    assert a["y"] < b["y"]

    # Add league asks what it plays, then fills in a standard league.
    maze = BY_KEY["rescue_maze"]
    host_page.goto(f"/t/{smoke.tournament.slug}/leagues/new/")
    # Nothing is picked yet: no standard leagues and no soccer settings until the host answers.
    expect(host_page.locator("#id_template_rescue_label")).to_be_hidden()
    expect(host_page.locator("#id_template_soccer_label")).to_be_hidden()
    expect(host_page.get_by_text("Soccer scoring")).to_be_hidden()
    pick(host_page.locator("#id_league_type"), value="rescue")
    expect(host_page.locator("#id_template_rescue_label")).to_be_visible()
    expect(host_page.locator("#id_template_soccer_label")).to_be_hidden()
    pick(host_page.locator("#id_template_rescue"), value=maze.key)
    expect(host_page.locator("#id_name")).to_have_value(maze.name)
    expect(host_page.locator("#id_abbrev")).to_have_value(maze.abbrev)
    expect(host_page.locator("#id_template_rescue_label")).to_be_visible()

    # CK-SETUP3-90 again with the wizard on, then CK-SETUP3-63 and 65 on the breaks panel.
    LeagueFactory(tournament=smoke.tournament, abbrev="SV", league_type="soccer")
    _at_step(smoke.tournament, "leagues")
    host_page.goto(f"/t/{smoke.tournament.slug}/")
    expect(host_page.get_by_text("Get set up")).to_have_count(0)
    expect(host_page.get_by_role("button", name="Show the setup checklist")).to_have_count(0)
    _at_step(smoke.tournament, "breaks")
    host_page.goto(f"/t/{smoke.tournament.slug}/calendar/")
    panel = host_page.locator("[data-breaks-panel]")
    expect(panel.get_by_text("Award / closing ceremony")).to_have_count(1)
    expect(panel.get_by_text("Closing ceremony", exact=True)).to_have_count(0)
    expect(panel.get_by_text("Award ceremony", exact=True)).to_have_count(0)
    expect(panel.locator('input[name="start__award"]')).to_have_value("15:00")
    screenshot("CK-SETUP3-63", panel)
    box = host_page.locator('input[name="minutes__lunch"]')
    for value in ("20", "47", "60", "1"):
        box.fill(value)
        assert box.evaluate("el => el.validity.valid"), value


def _assert_days_between_are_a_faded_accent(page):
    grid = page.locator(".date-range-grid")
    expect(grid.locator("button.in").first).to_be_visible()
    colours = page.evaluate(
        """() => {
          const bg = (el) => {
            const canvas = document.createElement('canvas');
            canvas.width = canvas.height = 1;
            const ctx = canvas.getContext('2d');
            ctx.fillStyle = getComputedStyle(el).backgroundColor;
            ctx.fillRect(0, 0, 1, 1);
            return Array.from(ctx.getImageData(0, 0, 1, 1).data);
          };
          const grid = document.querySelector('.date-range-grid');
          return {
            inside: bg(grid.querySelector('button.in')),
            edge: bg(grid.querySelector('button.s')),
            page: bg(document.body),
          };
        }"""
    )
    assert colours["inside"] != colours["page"] and colours["inside"] != colours["edge"]
    r, g, b = colours["inside"][:3]
    assert r > g > b  # the orange accent faded toward the page, not grey and not white


def test_a_league_page_the_wizard_opens_after_a_save_starts_at_its_message(host_page, smoke):
    """The scroll kept for a save belongs to the page that save opens: a league's page that an
    earlier save left scrolled down opens at its top when the wizard goes on to it."""
    page, tournament = host_page, smoke.tournament
    LeagueFactory(tournament=tournament, abbrev="SV", league_type="soccer")
    wizard.enable(tournament, steps={"basics": wizard.DONE})
    first, second = [p.league for p in wizard.positions(tournament) if p.step == "lset"]
    wizard.go(tournament, wizard.Position("lset", first))
    page.set_viewport_size({"width": 1200, "height": 520})
    page.emulate_media(reduced_motion="reduce")  # a scroll lands at once

    def save(abbrev):
        page.goto(f"/t/{tournament.slug}/leagues/{abbrev}/edit/")
        page.keyboard.press("Control+End")
        page.wait_for_function("window.scrollY > 300")
        page.locator("main form").get_by_role("button", name="Save", exact=True).last.click()

    save(second)  # not the wizard's league: the save leaves for the league's own page
    page.wait_for_url(f"**/leagues/{second}/")
    save(first)
    page.wait_for_url(f"**/leagues/{second}/edit/")
    # Scroll restoration runs after the load and a frame: wait for those, then look.
    page.wait_for_load_state("load")
    page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
    expect(
        page.locator(".messages-wrap").get_by_text("The setup wizard went on to")
    ).to_be_in_viewport()
