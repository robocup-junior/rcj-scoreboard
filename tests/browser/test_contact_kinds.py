"""Browser check for W3-E3: the contact kinds page, and a new kind as a sub-tick in the audience
tree of the compose page."""

import re

from playwright.sync_api import expect

from core.models import ContactKind
from core.tests.factories import TeamFactory
from tests.browser.conftest import assert_no_console_errors
from tests.browser.picklist import pick


def test_add_a_kind_and_it_appears_as_a_sub_tick_in_the_tree(host_page, smoke):
    page = host_page
    TeamFactory(league=smoke.league, name="Wolves")
    page.goto(f"/t/{smoke.tournament.slug}/contact-kinds/")
    expect(page.get_by_label("Name of Member")).to_be_visible()
    page.get_by_label("New contact kind").fill("Coach")
    page.get_by_role("button", name="Save").click()
    expect(page.get_by_label("Name of Coach")).to_be_visible()
    assert ContactKind.objects.filter(tournament=smoke.tournament, key="coach").exists()
    page.goto(f"/t/{smoke.tournament.slug}/mail/")
    hidden = page.locator('input[data-aud-contact][data-kind="coach"]')
    assert hidden.count() >= 1
    assert hidden.first.get_attribute("data-label") == "Coach"
    assert_no_console_errors(page)


def test_deleting_a_kind_in_use_is_a_red_confirmation_that_moves_the_contacts(host_page, smoke):
    from core.teams import contact_kinds

    page = host_page
    team = TeamFactory(league=smoke.league, name="Wolves")
    contact_kinds.add_kind(smoke.tournament, "Coach")
    team.contacts.create(email="c@example.test", kind="coach")
    page.goto(f"/t/{smoke.tournament.slug}/contact-kinds/")
    page.get_by_role("link", name="Delete").click()
    expect(page.get_by_text("1 contact")).to_be_visible()
    pick(page.locator("#move_to"), "Mentor")
    page.get_by_role("button", name="Move and delete").click()
    page.wait_for_url(re.compile(r"/contact-kinds/$"))
    assert team.contacts.get().kind == "mentor"
    assert not ContactKind.objects.filter(tournament=smoke.tournament, key="coach").exists()
    assert_no_console_errors(page)
