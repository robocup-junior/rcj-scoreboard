"""The judge screen designer's JavaScript: choosing a region of the live preview and changing what it
is linked to, adding a counter, Undo, and a question with rules. What Save writes and refuses is
tested beside the views (rescue/tests/test_judge_designer.py)."""

import re

import pytest
from django.conf import settings
from django.test import Client
from playwright.sync_api import expect

from core.models import TournamentMembership
from rescue.tests.factories import RescueMapFactory
from rescue.tests.rules_helpers import stage_url
from rescue.tests.views_helpers import _map_with_two_checkpoints, _member, _run_stage

LOP = "Lack of progress · Stretches between checkpoints"
LAST_LOP = "Lack of Progress · Stretch from last checkpoint"


@pytest.fixture
def designer(db, context, live_server, page):
    stage = _run_stage()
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
    region(page, "add:sc_last").click()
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
