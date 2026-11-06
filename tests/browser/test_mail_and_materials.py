"""Browser checks for the two scripts a unit test cannot see: the compose tree and the deadline bar."""

import json
import os
import re

from django.core import mail
from playwright.sync_api import expect

from core.models import TeamContact
from core.tests.factories import TeamFactory
from rescue.documents import DocumentConfig
from rescue.materials import use_standard_items
from tests.browser.conftest import assert_no_console_errors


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
    expect(page.get_by_role("heading", name="Send a mail")).to_be_visible()
    page.get_by_label("Subject").fill("Hello")
    page.locator(".ql-editor").fill("Hi ${team_name}")
    tree = page.locator("#audience-tree")
    tree.get_by_label("Soccer teams").check()
    expect(page.locator("#recipients")).to_contain_text(f"{league.teams.count()} teams match")
    page.locator("#audience-tree li[data-node=league] > label input").first.uncheck()
    expect(page.locator("#recipients")).to_contain_text("No teams match")
    tree.get_by_label("Soccer teams").check()
    page.locator("[data-team-tick]").first.uncheck()
    expect(page.locator("#recipients")).to_contain_text("1 unticked")
    _shot(page, "compose")
    audience = json.loads(page.locator("#audience-json").input_value())
    assert audience["sections"][0]["all"] is True
    page.get_by_role("button", name="Send now").click()
    page.get_by_role("button", name=re.compile("Send now")).click()
    page.wait_for_url("**/mail/outgoing/**")
    assert len(mail.outbox) == 1
    assert_no_console_errors(page)


def test_the_template_picker_fills_the_editor_and_save_as_template_adds_an_option(host_page, smoke):
    page = host_page
    _world(smoke)
    page.goto(f"/t/{smoke.tournament.slug}/mail/")
    page.get_by_label("Template", exact=True).select_option(label="Hand-in reminder")
    expect(page.get_by_label("Subject")).to_have_value(re.compile("Reminder"))
    expect(page.get_by_role("button", name=re.compile("Save as the saved text"))).to_be_visible()
    page.get_by_role("button", name="Save as template…").click()
    page.locator("#template-name").fill("Mine")
    page.get_by_role("button", name="Save the template").click()
    expect(page.locator("#template-status")).to_contain_text("Mine")
    assert_no_console_errors(page)


def test_the_deadline_bar_counts_the_ticks_and_the_shortcut_fills_it(host_page, smoke):
    page = host_page
    use_standard_items(smoke.league)
    page.goto(f"/t/{smoke.tournament.slug}/materials/")
    apply = page.get_by_role("button", name=re.compile("Set on the ticked rows"))
    expect(apply).to_be_disabled()
    page.get_by_label("Tick every item of SMK").check()
    expect(apply).to_have_text("Set on the ticked rows (4)")
    page.get_by_role("button", name="Two weeks before").click()
    expect(page.locator("#bar-time")).to_have_value("23:59")
    apply.click()
    page.wait_for_url("**/materials/")
    _shot(page, "materials")
    assert (
        DocumentConfig.objects.filter(league=smoke.league, default_deadline__isnull=False).count()
        == 4
    )
    expect(page.get_by_text(re.compile("AoE")).first).to_be_visible()
    assert_no_console_errors(page)
