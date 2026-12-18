"""The judge screen designer's JavaScript: choosing a region of the live preview and changing what it
is linked to, adding a counter, Undo, and a question with rules. What Save writes and refuses is
tested beside the views (rescue/tests/test_judge_designer.py)."""

import re

import pytest
from django.conf import settings
from django.test import Client
from playwright.sync_api import expect

from core.models import TournamentMembership
from rescue.rules.service import rule_set_for
from rescue.tests.factories import RescueMapFactory
from rescue.tests.rules_helpers import stage_url
from rescue.tests.views_helpers import _map_with_two_checkpoints, _member, _run_stage

LOP = "Lack of progress · Stretches between checkpoints"
LAST_LOP = "Lack of Progress · Stretch from last checkpoint"


def open_designer(context, live_server, page, year=None):
    stage = _run_stage()
    if year:  # a rule set no template matches: the screen starts empty
        rules = rule_set_for(stage)
        rules.year = year
        rules.save()
    RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    client = Client()
    client.force_login(_member(stage.league.tournament, TournamentMembership.Role.HOST))
    cookie = client.cookies[settings.SESSION_COOKIE_NAME].value
    context.add_cookies(
        [{"name": settings.SESSION_COOKIE_NAME, "value": cookie, "url": live_server.url}]
    )
    page.goto(stage_url("rescue:stage_judge_screen", stage))
    expect(page.locator("#jd-preview [data-sel]").first).to_be_visible()
    return page


@pytest.fixture
def designer(db, context, live_server, page):
    return open_designer(context, live_server, page)


@pytest.fixture
def empty_designer(db, context, live_server, page):
    return open_designer(context, live_server, page, year=2031)


def region(page, selector):
    return page.locator(f'#jd-preview [data-sel="{selector}"]')


def add_counter(page, label):
    region(page, "add:sc_stretch").click()
    inspector = page.locator("#jd-insp")
    inspector.get_by_label("Kind").select_option("counter")
    inspector.get_by_label("Label").fill(label)
    inspector.get_by_label("Linked to").select_option(label=LOP)
    inspector.get_by_role("button", name="Add element").click()


def test_a_region_chosen_in_the_preview_opens_in_the_inspector_and_a_new_counter_can_be_undone(
    designer,
):
    page = designer
    region(page, "el:in_exit").click()
    inspector = page.locator("#jd-insp")
    expect(inspector.get_by_label("Label")).to_have_value("Exit bonus reached")
    page.keyboard.press("Escape")
    expect(inspector.get_by_text("Nothing selected")).to_be_visible()

    add_counter(page, "Robot touched the wall")
    new = region(page, "el:el_1")
    expect(new).to_contain_text("Robot touched the wall")
    expect(page.locator("#jd-save")).to_be_enabled()

    inspector.get_by_label("Linked to").select_option(
        label=LAST_LOP
    )  # relink: the preview is drawn again
    expect(inspector.get_by_label("Linked to")).to_have_value("list1|lop||")
    expect(region(page, "el:el_1")).to_have_class(re.compile("is-selected"))

    page.locator("#jd-undo").click()  # the relink
    page.keyboard.press("Control+z")  # the counter
    expect(region(page, "el:el_1")).to_have_count(0)
    expect(page.locator("#jd-save")).to_be_disabled()


def test_a_yes_no_question_that_fills_nothing_shows_its_rules_and_saving_it_says_scores_are_unchanged(
    designer,
):
    page = designer
    region(page, "add:sc_stretch").click()
    inspector = page.locator("#jd-insp")
    inspector.get_by_label("Kind").select_option("yesno")
    inspector.get_by_label("Label").fill("Robot lifted")
    inspector.get_by_role("button", name="Add element").click()
    inspector.get_by_role("button", name="+ Add a rule").click()
    expect(inspector.get_by_text("Shared by", exact=False)).to_have_count(
        0
    )  # one stage on the rules
    page.locator("#jd-save").click()
    expect(page.locator("#jd-status")).to_contain_text("No score changes")

    inspector.get_by_label("Answer").select_option("no")
    inspector.get_by_label("What happens").select_option("add")
    expect(inspector.get_by_text("Changes scores").first).to_be_visible()
    page.locator("#jd-save").click()
    expect(page.locator("#jd-rescore")).to_be_visible()
    expect(page.locator("#jd-status")).to_contain_text("Scores change")


def test_an_empty_screen_gets_a_section_and_a_chip_and_a_label_typed_during_a_save_stays_unsaved(
    empty_designer,
):
    page = empty_designer
    cards = page.locator("#jd-cards")
    cards.get_by_role("button", name="Add a section to Scoring").click()
    expect(page.locator("#jd-insp").get_by_label("Name")).to_have_value("Section 1")
    cards.get_by_role("button", name=re.compile("Add a chip for")).first.click()
    expect(page.locator("#jd-insp").get_by_label("Label")).not_to_have_value("")

    page.evaluate(
        """() => { const f = window.fetch; window.fetch = (u, o) => /"save"/.test(o.body)
        ? new Promise(r => setTimeout(r, 600)).then(() => f(u, o)) : f(u, o); }"""
    )
    page.locator("#jd-save").click()
    expect(page.locator("#jd-save")).to_be_disabled()  # one Save at a time
    page.wait_for_timeout(250)  # the preview round trip is over: the Save request is out
    page.locator("#jd-insp").get_by_label("Label").fill("Typed while saving")
    expect(page.locator("#jd-status")).to_contain_text("Unsaved changes")
    expect(page.locator("#jd-notice")).to_be_hidden()
    expect(page.locator("#jd-save")).to_be_enabled()


def add_last_stretch_question(page, label):
    """A Yes/No question in the last stretch's section: asked once per run."""
    region(page, "add:sc_last").click()
    inspector = page.locator("#jd-insp")
    inspector.get_by_label("Kind").select_option("yesno")
    inspector.get_by_label("Label").fill(label)
    inspector.get_by_role("button", name="Add element").click()


def targets_after_moving_to_every_stretch(page):
    """What the screen offers a rule of the chosen question to change once it sits in "Every stretch"."""
    inspector = page.locator("#jd-insp")
    inspector.get_by_label("Page and place").select_option("scoring/sc_stretch")
    inspector.get_by_role("button", name="+ Add a rule").click()
    inspector.get_by_label("What happens").select_option("add")
    return inspector.get_by_label("What it changes")


def test_moving_a_saved_question_keeps_the_rules_it_may_have_as_the_server_stores_them(designer):
    """The server keeps the stored per-run / per-round of a saved question, whatever page it moves
    to, and refuses a rule on a round's field for a per-run question: the screen must not offer it."""
    page = designer
    add_last_stretch_question(page, "Robot lifted")
    page.locator("#jd-save").click()
    expect(page.locator("#jd-status")).to_contain_text("No score changes")

    targets = targets_after_moving_to_every_stretch(page)
    expect(targets).to_be_visible()
    expect(targets.locator("option", has_text="Lack of progress")).to_have_count(0)


def test_moving_a_question_that_is_not_saved_yet_follows_its_place(designer):
    page = designer
    add_last_stretch_question(page, "Robot lifted")
    targets = targets_after_moving_to_every_stretch(page)
    expect(targets.locator("option", has_text="Lack of progress")).to_have_count(1)


def test_a_card_the_organizer_closed_stays_closed_and_one_with_no_work_starts_closed(designer):
    page = designer
    checks = page.locator("details[data-card=checks]")
    expect(checks).not_to_have_attribute("open", "")  # nothing to fix: closed
    page.locator("details[data-card=checks] > summary").click()
    expect(checks).to_have_attribute("open", "")
    region(page, "el:in_exit").click()  # a redraw keeps what the organizer chose
    expect(checks).to_have_attribute("open", "")
    page.locator("details[data-card=checks] > summary").click()  # the organizer closes it again
    expect(checks).not_to_have_attribute("open", "")
    region(page, "el:in_exit").click()  # a redraw of the cards
    expect(checks).not_to_have_attribute("open", "")
    expect(checks).not_to_have_attribute("open", "")
