"""Browser checks for W3-D1, the setup wizard and settings fixes (checklist SETUP3.md):
the duration box (WZ-01), one Award / closing ceremony (WZ-02, TP-13), the paused bar (WZ-04),
no setup checklist (SETUP-6, WZ-05), the day-range colour (WZ-06), default / changed markers
(SW3-1), the pre-filled hours (LF-03), the tie-break layout (LF-04), Reset to the type's
leagues on Field Edit (LF-05) and Grid start next to Hours (LF-06)."""

import datetime

import pytest
from playwright.sync_api import expect

from core.models import Tournament
from core.setup import wizard
from core.tests.factories import LeagueFactory
from tests.browser.conftest import open_picklist
from tests.browser.picklist import pick
from tests.helpers import make_caller


def _sign_in(context, live_server, user):
    from django.conf import settings
    from django.test import Client

    client = Client()
    client.force_login(user)
    cookie = client.cookies[settings.SESSION_COOKIE_NAME].value
    context.add_cookies(
        [{"name": settings.SESSION_COOKIE_NAME, "value": cookie, "url": live_server.url}]
    )


def _at_step(tournament, key):
    wizard.enable(tournament, steps={"basics": wizard.DONE})
    wizard.go(tournament, wizard.Position(key))


@pytest.mark.ledger("WZ-01", "WZ-02", "TP-13", "DW7-L40")
def test_ck_setup3_63_65_the_breaks_panel_has_one_award_line_and_the_duration_box_takes_any_number(
    host_page, smoke, screenshot
):
    LeagueFactory(tournament=smoke.tournament, abbrev="SV", league_type="soccer")
    _at_step(smoke.tournament, "breaks")
    host_page.goto(f"/t/{smoke.tournament.slug}/calendar/")
    # CK-SETUP3-63: one Award / closing ceremony line.
    panel = host_page.locator("[data-breaks-panel]")
    expect(panel.get_by_text("Award / closing ceremony")).to_have_count(1)
    expect(panel.get_by_text("Closing ceremony", exact=True)).to_have_count(0)
    expect(panel.get_by_text("Award ceremony", exact=True)).to_have_count(0)
    expect(panel.locator('input[name="start__award"]')).to_have_value("15:00")
    screenshot("CK-SETUP3-63", panel)
    # CK-SETUP3-65: the duration box accepts any whole number.
    box = host_page.locator('input[name="minutes__lunch"]')
    for value in ("20", "47", "60", "1"):
        box.fill(value)
        assert box.evaluate("el => el.validity.valid"), value


@pytest.mark.ledger("WZ-04", "SETUP-6", "WZ-05")
def test_ck_setup3_66_90_91_no_checklist_a_paused_bar_and_the_last_step_ends_on_the_to_do_list(
    host_page, smoke
):
    slug = smoke.tournament.slug
    # CK-SETUP3-90: no setup checklist panel or toggle, with the wizard off, on, and on Edit.
    host_page.goto(f"/t/{slug}/")
    expect(host_page.get_by_text("Get set up")).to_have_count(0)
    expect(host_page.get_by_role("button", name="Show the setup checklist")).to_have_count(0)
    _at_step(smoke.tournament, "leagues")
    host_page.goto(f"/t/{slug}/")  # the dashboard is no step of the wizard
    expect(host_page.get_by_text("Get set up")).to_have_count(0)
    expect(host_page.get_by_role("button", name="Show the setup checklist")).to_have_count(0)
    # CK-SETUP3-66: the paused bar says Go back to Setup Wizard.
    expect(host_page.locator("[data-wizard-bar]")).to_contain_text("Setup is paused")
    expect(
        host_page.locator("[data-wizard-bar]").get_by_role("button", name="Go back to Setup Wizard")
    ).to_be_visible()
    expect(host_page.get_by_text("Return to step")).to_have_count(0)
    host_page.goto(f"/t/{slug}/edit/")
    expect(host_page.get_by_text("Hide the setup checklist")).to_have_count(0)
    # CK-SETUP3-91: finishing the last step leads to the to-do list.
    _at_step(smoke.tournament, wizard.LAST)
    host_page.goto(wizard.page_url(smoke.tournament, wizard.Position(wizard.LAST)))
    host_page.get_by_role("button", name="Finish setup").click()
    host_page.wait_for_url("**#todo")
    assert host_page.url.endswith("/#todo") and "/setup/" not in host_page.url


@pytest.mark.ledger("WZ-06", "SW3-1", "WZ-08", "VA-05")
def test_ck_setup3_16_17_markers_on_setup_options_and_no_volunteer_switches(
    host_page, smoke, screenshot
):
    host_page.goto(f"/t/{smoke.tournament.slug}/edit/")
    section = host_page.locator("[data-setup-options]")
    # CK-SETUP3-17: the volunteer switches are not in the setup options.
    for text in ("join link", "volunteer application", "accept or decline"):
        expect(section.get_by_text(text)).to_have_count(0)
    titles = section.locator("[data-opt-group] .pl-title")
    assert titles.all_inner_texts()[:3] == ["Rescue", "OnStage", "Soccer"]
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


@pytest.mark.ledger("LF-03", "DW7-L36", "WZ-06")
def test_ck_setup3_09_45_new_tournament_hours_apply_when_untouched_not_when_typed_and_days_fade(
    page, context, live_server, smoke
):
    _sign_in(context, live_server, make_caller("region_admin", smoke.tournament))
    region = smoke.tournament.region
    for slug, typed in (("untouched-open", None), ("typed-open", "10:15")):
        page.goto("/tournaments/new/")
        expect(page.get_by_label("Hours: from", exact=True)).to_have_value("09:00")
        expect(page.get_by_label("Hours: to", exact=True)).to_have_value("17:00")
        page.get_by_label("Name", exact=True).fill(slug)
        page.get_by_label("Slug").fill(slug)
        open_picklist(page, 'input[name="region"]')
        page.locator(f'input[name="region"][value="{region}"]').check()
        page.locator('input[data-date-range="start"]').fill("2027-03-05")
        page.locator('input[data-date-range="end"]').fill("2027-03-09")
        page.locator('input[data-date-range="end"]').dispatch_event("change")
        if not typed:
            _assert_days_between_are_a_faded_accent(page)  # CK-SETUP3-45
        if typed:
            page.get_by_label("Hours: from", exact=True).fill(typed)
        page.get_by_role("button", name="Create tournament").click()
        page.wait_for_url(lambda url: "/tournaments/new/" not in url)
    untouched = Tournament.objects.get(slug="untouched-open")
    typed = Tournament.objects.get(slug="typed-open")
    assert (untouched.day_starts_at, untouched.day_ends_at) == (datetime.time(9), datetime.time(17))
    assert typed.day_starts_at == datetime.time(10, 15)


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


@pytest.mark.ledger("LF-04", "DW7-L36", "LF-06", "DW7-L35")
def test_ck_setup3_68_69_league_edit_tie_break_box_top_left_and_grid_start_with_the_hours(
    host_page, smoke
):
    host_page.goto(f"/t/{smoke.tournament.slug}/leagues/{smoke.league.abbrev}/edit/")
    # CK-SETUP3-68: the order box is on the left, the available box a little lower.
    chosen = host_page.locator(".tiebreak-chosen")
    available = host_page.locator(".tiebreak-available")
    expect(chosen).to_be_visible()
    a, b = chosen.bounding_box(), available.bounding_box()
    assert a["x"] < b["x"]
    assert a["y"] < b["y"]
    # CK-SETUP3-69: Grid start sits with the hours, not with the match timing.
    hours = host_page.locator("fieldset", has=host_page.locator("legend", has_text="Hours"))
    expect(hours.get_by_label("Grid start")).to_be_visible()
    timing = host_page.locator("fieldset", has=host_page.locator("legend", has_text="Match timing"))
    expect(timing.get_by_label("Grid start")).to_have_count(0)


def test_add_league_asks_what_it_plays_then_fills_in_a_standard_league(host_page, smoke):
    from core.league_catalog import BY_KEY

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
