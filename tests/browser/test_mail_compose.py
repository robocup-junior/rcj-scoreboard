"""Browser checks for the compose tree and the template picker, which a unit test cannot see."""

import os
import re

from django.core import mail
from playwright.sync_api import expect

from core.models import TeamContact
from core.tests.factories import TeamFactory
from tests.browser.conftest import assert_no_console_errors, open_picklist
from tests.browser.picklist import pick


def _shot(page, name):
    """``BROWSER_SHOTS=<dir>`` saves a full-page picture of the screen for a look at the layout."""
    if os.environ.get("BROWSER_SHOTS"):
        page.screenshot(path=f"{os.environ['BROWSER_SHOTS']}/{name}.png", full_page=True)


def _world(smoke):
    league = smoke.league
    for name in ("Alpha", "Beta"):
        team = TeamFactory(league=league, name=name)
        TeamContact.objects.create(team=team, email=f"{name.lower()}@x.test", kind="mentor")
    return league


def test_the_tree_fills_the_recipients_and_a_send_goes_out(host_page, smoke):
    page, league = host_page, _world(smoke)
    page.goto(f"/t/{smoke.tournament.slug}/mail/")
    expect(page.get_by_role("heading", name="Send a message")).to_be_visible()
    page.get_by_label("Subject").fill("Hello")
    page.locator(".ql-editor").fill("Hi ${team_name}")
    tree = page.locator("[data-audience-tree]")
    soccer = tree.locator('input[name="audience"][value="s:teams:soccer"]')
    open_picklist(tree, 'input[value="s:teams:soccer"]')
    soccer.check()
    expect(page.locator("#recipients")).to_contain_text(f"{league.teams.count()} teams match")
    expect(tree.locator("[data-aud-live-text]")).to_contain_text("teams")
    soccer.uncheck()
    expect(page.locator("#recipients")).to_contain_text("No teams match")
    soccer.check()
    page.keyboard.press("Escape")  # close the list: it covers the recipients
    page.locator("[data-team-tick]").first.uncheck()
    expect(page.locator("#recipients")).to_contain_text("1 unticked")
    _shot(page, "compose")
    page.get_by_role("button", name="Send now").click()
    page.get_by_role("button", name=re.compile("Send now")).click()
    page.wait_for_url("**/mail/outgoing/**")
    assert len(mail.outbox) == 1
    assert_no_console_errors(page)


def test_the_template_picker_fills_the_editor_and_save_as_template_adds_an_option(host_page, smoke):
    page = host_page
    _world(smoke)
    page.goto(f"/t/{smoke.tournament.slug}/mail/")
    pick(page.locator("#template-pick"), "Document reminder")
    expect(page.get_by_label("Subject")).to_have_value(re.compile("Reminder"))
    save_to = page.get_by_role("button", name='Save to "Document reminder"', exact=True)
    expect(save_to).to_be_visible()
    page.get_by_role("button", name="Save as template…").click()
    page.locator("#template-name").fill("Mine")
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.locator("#template-status")).to_contain_text("Mine")
    assert_no_console_errors(page)
