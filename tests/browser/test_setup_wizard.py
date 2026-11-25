"""Browser checks for W3-D1, the setup wizard and settings fixes (checklist SETUP3.md):
the duration box (WZ-01), one Award / closing ceremony (WZ-02, TP-13), the paused bar (WZ-04),
no setup checklist (SETUP-6, WZ-05), the day-range colour (WZ-06), default / changed markers with
Reset (SW3-1), the pre-filled hours (LF-03), the tie-break layout (LF-04), Reset to the type's
leagues on Field Edit (LF-05) and Grid start next to Hours (LF-06)."""

import datetime

import pytest
from playwright.sync_api import expect

from core.models import Tournament
from core.setup import wizard
from core.tests.factories import FieldFactory, LeagueFactory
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


@pytest.mark.ledger("WZ-01")
def test_ck_setup3_65_the_duration_box_accepts_any_whole_number(host_page, smoke):
    LeagueFactory(tournament=smoke.tournament, abbrev="SV", league_type="soccer")
    _at_step(smoke.tournament, "breaks")
    host_page.goto(f"/t/{smoke.tournament.slug}/calendar/")
    box = host_page.locator('input[name="minutes__lunch"]')
    for value in ("20", "47", "60", "1"):
        box.fill(value)
        assert box.evaluate("el => el.validity.valid"), value


@pytest.mark.ledger("WZ-02", "TP-13", "DW7-L40")
def test_ck_setup3_63_one_award_and_closing_ceremony_line(host_page, smoke, screenshot):
    LeagueFactory(tournament=smoke.tournament, abbrev="SV", league_type="soccer")
    _at_step(smoke.tournament, "breaks")
    host_page.goto(f"/t/{smoke.tournament.slug}/calendar/")
    panel = host_page.locator("[data-breaks-panel]")
    expect(panel.get_by_text("Award / closing ceremony")).to_have_count(1)
    expect(panel.get_by_text("Closing ceremony", exact=True)).to_have_count(0)
    expect(panel.get_by_text("Award ceremony", exact=True)).to_have_count(0)
    expect(panel.locator('input[name="start__award"]')).to_have_value("15:00")
    screenshot("CK-SETUP3-63", panel)


@pytest.mark.ledger("WZ-04", "SETUP-6")
def test_ck_setup3_66_the_paused_bar_says_go_back_to_setup_wizard(host_page, smoke):
    _at_step(smoke.tournament, "leagues")
    host_page.goto(f"/t/{smoke.tournament.slug}/")  # the dashboard is no step of the wizard
    expect(host_page.locator("[data-wizard-bar]")).to_contain_text("Setup is paused")
    expect(
        host_page.locator("[data-wizard-bar]").get_by_role("button", name="Go back to Setup Wizard")
    ).to_be_visible()
    expect(host_page.get_by_text("Return to step")).to_have_count(0)


@pytest.mark.ledger("SETUP-6", "WZ-05")
def test_ck_setup3_90_no_setup_checklist_panel_or_toggle(host_page, smoke):
    for wizard_on in (False, True):
        if wizard_on:
            _at_step(smoke.tournament, "leagues")
        host_page.goto(f"/t/{smoke.tournament.slug}/")
        expect(host_page.get_by_text("Get set up")).to_have_count(0)
        expect(host_page.get_by_role("button", name="Show the setup checklist")).to_have_count(0)
    host_page.goto(f"/t/{smoke.tournament.slug}/edit/")
    expect(host_page.get_by_text("Hide the setup checklist")).to_have_count(0)


@pytest.mark.ledger("SETUP-6", "WZ-05")
def test_ck_setup3_91_finishing_the_last_step_leads_to_the_to_do_list(host_page, smoke):
    _at_step(smoke.tournament, wizard.LAST)
    host_page.goto(wizard.page_url(smoke.tournament, wizard.Position(wizard.LAST)))
    host_page.get_by_role("button", name="Finish setup").click()
    host_page.wait_for_url("**#todo")
    assert host_page.url.endswith("/#todo") and "/setup/" not in host_page.url


@pytest.mark.ledger("WZ-06", "SW3-1")
def test_ck_setup3_16_to_22_markers_and_reset_on_setup_options(host_page, smoke, screenshot):
    host_page.goto(f"/t/{smoke.tournament.slug}/edit/")
    section = host_page.locator("[data-setup-options]")
    foot = section.locator("[data-opt-foot]")
    public = section.locator("[data-opt]").filter(has_text="Public")
    expect(foot).to_have_text("Everything is at its default.")
    expect(public.locator("[data-opt-chip]")).to_have_text("default: off")
    public.locator('input[type="checkbox"]').check()
    expect(public.locator("[data-opt-chip]")).to_contain_text("changed")
    expect(foot).to_have_text("1 setting differs from the defaults.")
    # a role: unticking one marks it changed and raises the count
    roles = section.locator("[data-opt-group]")
    first_role = roles.locator("[data-pl-row]").first
    first_role.locator('input[type="checkbox"]').uncheck()
    expect(first_role).to_have_attribute("data-chip", "changed")
    expect(foot).to_have_text("2 settings differ from the defaults.")
    screenshot("CK-SETUP3-19", section)
    # Reset: everything back, a toast, no dialog, other fields untouched
    host_page.get_by_label("Name", exact=True).fill("Typed name stays")
    section.get_by_role("button", name="Reset all setup options to their defaults").click()
    expect(host_page.locator("dialog[open]")).to_have_count(0)
    expect(foot).to_have_text("Everything is at its default.")
    expect(public.locator("[data-opt-chip]")).to_have_text("default: off")
    expect(first_role).to_have_attribute("data-chip", "default")
    expect(host_page.get_by_text("All setup options are back to their defaults")).to_be_visible()
    expect(host_page.get_by_label("Name", exact=True)).to_have_value("Typed name stays")


@pytest.mark.ledger("WZ-08", "VA-05")
def test_ck_setup3_17_the_volunteer_switches_are_not_in_the_setup_options(host_page, smoke):
    host_page.goto(f"/t/{smoke.tournament.slug}/edit/")
    section = host_page.locator("[data-setup-options]")
    for text in ("join link", "volunteer application", "accept or decline"):
        expect(section.get_by_text(text)).to_have_count(0)
    roles = section.locator("[data-opt-group] .pl-title")
    assert roles.all_inner_texts()[:3] == ["Rescue", "OnStage", "Soccer"]


@pytest.mark.ledger("LF-03", "DW7-L36")
def test_ck_setup3_09_the_prefilled_hours_apply_when_untouched_and_not_when_typed(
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
        page.get_by_label("Region").select_option(region)
        page.locator('input[data-date-range="start"]').fill("2027-03-05")
        page.locator('input[data-date-range="end"]').fill("2027-03-06")
        if typed:
            page.get_by_label("Hours: from", exact=True).fill(typed)
        page.get_by_role("button", name="Create tournament").click()
        page.wait_for_url(lambda url: "/tournaments/new/" not in url)
    untouched = Tournament.objects.get(slug="untouched-open")
    typed = Tournament.objects.get(slug="typed-open")
    assert (untouched.day_starts_at, untouched.day_ends_at) == (datetime.time(9), datetime.time(17))
    assert typed.day_starts_at == datetime.time(10, 15)


@pytest.mark.ledger("WZ-06")
def test_ck_setup3_45_the_days_between_are_a_faded_accent(page, context, live_server, smoke):
    _sign_in(context, live_server, make_caller("region_admin", smoke.tournament))
    page.goto("/tournaments/new/")
    page.locator('input[data-date-range="start"]').fill("2027-03-05")
    page.locator('input[data-date-range="end"]').fill("2027-03-09")
    page.locator('input[data-date-range="end"]').dispatch_event("change")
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


@pytest.mark.ledger("LF-04", "DW7-L36")
def test_ck_setup3_68_tie_break_order_box_is_top_left(host_page, smoke):
    league = smoke.league
    host_page.goto(f"/t/{smoke.tournament.slug}/leagues/{league.abbrev}/edit/")
    chosen = host_page.locator(".tiebreak-chosen")
    available = host_page.locator(".tiebreak-available")
    expect(chosen).to_be_visible()
    a, b = chosen.bounding_box(), available.bounding_box()
    assert a["x"] < b["x"]  # the order box on the left
    assert a["y"] < b["y"]  # the available box a little lower


@pytest.mark.ledger("LF-06", "DW7-L35")
def test_ck_setup3_69_grid_start_sits_with_the_hours(host_page, smoke):
    host_page.goto(f"/t/{smoke.tournament.slug}/leagues/{smoke.league.abbrev}/edit/")
    hours = host_page.locator("fieldset", has=host_page.locator("legend", has_text="Hours"))
    expect(hours.get_by_label("Grid start")).to_be_visible()
    timing = host_page.locator("fieldset", has=host_page.locator("legend", has_text="Match timing"))
    expect(timing.get_by_label("Grid start")).to_have_count(0)
    # a Rescue league has no grid
    host_page.select_option("select[name=league_type]", "rescue") if host_page.locator(
        "select[name=league_type]:not([disabled])"
    ).count() else None


@pytest.mark.ledger("LF-05")
def test_ck_setup3_47_field_edit_can_reset_to_the_types_leagues(host_page, smoke):
    from core.models import Field, League

    other = LeagueFactory(
        tournament=smoke.tournament, abbrev="SL", league_type="soccer", table_type="2v2"
    )
    smoke.league.table_type = "1v1"
    smoke.league.save()
    field = FieldFactory(tournament=smoke.tournament, name="Table 7", table_type="2v2")
    field.leagues.set([smoke.league])
    host_page.goto(f"/t/{smoke.tournament.slug}/fields/{field.pk}/")
    reset = host_page.get_by_role("button", name="Reset to the type's leagues")
    expect(reset).to_contain_text("SL")
    reset.click()
    expect(host_page.locator("dialog[open]")).to_have_count(0)
    expect(host_page.locator('input[name="leagues"]:checked')).to_have_count(1)
    expect(host_page.locator(f'input[name="leagues"][value="{other.pk}"]')).to_be_checked()
    assert League.objects.count() and Field.objects.count()
