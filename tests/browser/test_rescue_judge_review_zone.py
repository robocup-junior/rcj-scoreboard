"""The Review page's scoring zone is one screen on a tablet (D134): Next: sign scrolls to the signing
section under the fold, and a map that holds more than the list tile makes the list scroll inside its
tile, never the page above the fold."""

import re

import pytest
from django.conf import settings
from django.test import Client
from playwright.sync_api import expect

from rescue.tests.judge_views_helpers import LOG, JudgedRun, judge_url
from tests.browser.judge_pages import with_flows

NUMBER = re.compile(r"^-?\d+$")
TABLET = {"width": 1280, "height": 800}


@pytest.fixture
def judged(db, context, live_server):
    world = JudgedRun(Client())
    cookie = world.client.cookies[settings.SESSION_COOKIE_NAME].value
    context.add_cookies(
        [{"name": settings.SESSION_COOKIE_NAME, "value": cookie, "url": live_server.url}]
    )
    world.started(LOG)
    return world


def open_review(page, world):
    page.set_viewport_size(TABLET)
    page.goto(judge_url("review", world.stage, world.run))
    expect(page.locator("#judge-app .rj")).to_be_visible()
    expect(page.locator("[data-score]").first).to_have_text(NUMBER)


def top(page, selector):
    return page.eval_on_selector(selector, "e => e.getBoundingClientRect().top")


def bottom(page, selector):
    return page.eval_on_selector(selector, "e => e.getBoundingClientRect().bottom")


def test_next_sign_scrolls_to_the_signing_under_the_fold_and_back(page, judged):
    open_review(page, judged)

    assert page.evaluate("scrollY") == 0
    assert bottom(page, ".rj-next .rj-btn") <= TABLET["height"]
    assert top(page, ".rj-zone-sign") >= TABLET["height"] - 1  # signing is under the fold

    page.get_by_role("button", name="Next: sign →").click()
    expect(page.locator('[data-in="judgeName"]')).to_be_in_viewport()
    assert page.evaluate("scrollY") > 0

    page.get_by_role("button", name="↑ Scoring").click()
    expect(page.locator(".rj-t-rv_list")).to_be_in_viewport()
    expect(page.get_by_role("button", name="Next: sign →")).to_be_in_viewport()


def with_map(page, stretches, gaps):
    """The bundle's map has ``stretches`` stretches and ``gaps`` gaps (the review list draws from it)."""

    def change(bundle):
        rounds = bundle["map"]["rounds"]
        for n in range(len(rounds), stretches):
            rounds.insert(-1, {**rounds[0], "id": f"cp:{n + 1}", "zone": False, "last": False})
        bundle["map"]["chips"]["in_gap"] = [
            {
                "id": f"in_gap@{n},0,0#0",
                "input": "in_gap",
                "tile": f"{n},0,0",
                "wall": None,
                "type": None,
                "name": "Gap",
                "round": "cp:1",
                "values": {},
                "state": None,
                "weight": 1,
            }
            for n in range(gaps)
        ]

    with_flows(page, change)


def test_the_template_sample_fits_one_screen_and_a_bigger_map_scrolls_inside_the_list_tile(
    page, judged
):
    with_map(page, stretches=4, gaps=10)  # the sample the designer measures a template against
    open_review(page, judged)
    body = page.locator(".rj-t-rv_list > .rj-tile-body")
    assert body.evaluate("e => e.scrollHeight <= e.clientHeight + 1")
    expect(body).not_to_have_class(re.compile(r"\bis-(tight|scroll)\b"))

    page.unroute_all()
    with_map(page, stretches=8, gaps=20)  # the designer's Note: no tile holds it
    open_review(page, judged)
    expect(body).to_have_class(re.compile(r"\bis-scroll\b"))
    expect(body).to_have_attribute("data-more", "")  # the hint that there is more below
    assert page.evaluate("scrollY") == 0
    assert bottom(page, ".rj-next .rj-btn") <= TABLET["height"]

    body.evaluate("e => { e.scrollTop = e.scrollHeight; }")
    expect(body).not_to_have_attribute("data-more", "")
    assert page.evaluate("scrollY") == 0

    # a tap redraws the page; the list keeps its place
    before = body.evaluate("e => e.scrollTop")
    body.evaluate("e => e.querySelectorAll('.rj-grp h3 .rj-btn')[2].click()")
    expect(page.get_by_role("button", name="✓ Done")).to_have_count(1)
    assert body.evaluate("e => e.scrollTop") == before


def test_on_a_locked_run_the_button_still_scrolls_to_the_signatures(page, judged):
    with_flows(page, lambda bundle: bundle["run"].update(locked=True))
    open_review(page, judged)

    button = page.get_by_role("button", name="Signatures ↓")
    expect(button).to_be_enabled()
    button.click()
    page.wait_for_function("scrollY > 0")
    down = page.evaluate("scrollY")
    page.get_by_role("button", name="↑ Scoring").click()
    page.wait_for_function("y => scrollY < y", arg=down)
