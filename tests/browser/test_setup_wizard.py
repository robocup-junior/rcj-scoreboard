"""Browser checks for the setup pages (checklist SETUP3.md), the JS and layout that a view test
cannot see: default / changed markers on the setup options (SW3-1, WZ-06), the tie-break layout
(LF-04) and the add-league form that asks what it plays (one stage each).

Dropped in round 2 (a view test has the rule): the breaks panel's one Award / closing line
(core/tests/test_breaks_setup.py::test_there_is_one_award_and_closing_line_and_no_separate_closing_line),
the paused bar, no setup checklist and Finish setup leading to #todo
(core/tests/test_setup_wizard.py), the volunteer switches
(core/tests/test_setup_options_d1.py), Grid start next to Hours (same file), the pre-filled
hours (same file, create form)."""

import pytest
from playwright.sync_api import expect

from core.league_catalog import BY_KEY
from tests.browser.conftest import open_picklist
from tests.browser.picklist import pick


@pytest.mark.ledger("WZ-06", "SW3-1", "LF-04", "DW7-L36")
def test_ck_setup3_16_68_markers_on_setup_options_tie_break_layout_and_add_league(
    host_page, smoke, screenshot
):
    host_page.goto(f"/t/{smoke.tournament.slug}/edit/")
    section = host_page.locator("[data-setup-options]")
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
