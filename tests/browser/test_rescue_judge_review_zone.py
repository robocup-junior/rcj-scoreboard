"""The Review page's scoring zone aims at one screen on a tablet (D134, D144): Next: sign scrolls to the signing
section under the fold, and a map that holds more than the list tile shows the list smaller (D146)."""

import re

import pytest
from django.conf import settings
from django.test import Client
from playwright.sync_api import expect

from rescue.tests.judge_views_helpers import LOG, JudgedRun, judge_url
from tests.browser.judge_pages import open_designer, with_flows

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


def with_map(page, stretches, gaps):
    """The bundle's map has ``stretches`` stretches and ``gaps`` gaps (the review list draws from it)."""

    def change(bundle):
        rounds = bundle["map"]["rounds"]
        for n in range(len(rounds), stretches):
            rounds.insert(-1, {**rounds[0], "id": f"cp:{n + 1}", "zone": False, "last": False})
        bundle["map"]["rows"] = [r for r in bundle["map"]["rows"] if r["input"] != "in_gap"] + [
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


def list_tile(page):
    """The list tile's height on screen, its share of the tile area, what its body has to scroll and how small it shows."""
    return page.evaluate(
        """() => {
          const tile = document.querySelector('.rj-t-rv_list');
          const body = tile.firstElementChild;
          const area = document.querySelector('.rj-grid').getBoundingClientRect().height;
          return { height: tile.getBoundingClientRect().height, share: tile.getBoundingClientRect().height / area,
                   inside: body.scrollHeight - body.clientHeight,
                   scale: new DOMMatrix(getComputedStyle(body).transform).a };
        }"""
    )


def test_the_scoring_zone_is_one_screen_and_next_sign_scrolls_under_the_fold_and_back(page, judged):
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
    # a bigger map shows the list smaller
    with_map(page, stretches=4, gaps=10)  # the sample the designer measures a template against
    open_review(page, judged)
    sample = list_tile(page)
    assert bottom(page, ".rj-next .rj-btn") <= TABLET["height"]

    page.unroute_all()
    with_map(page, stretches=8, gaps=20)  # no tile was designed for this
    open_review(page, judged)
    bigger = list_tile(page)
    assert abs(bigger["share"] - sample["share"]) < 0.005  # the tile keeps its share
    assert bigger["scale"] < sample["scale"] - 0.05  # its content is what gives
    assert bigger["inside"] <= 0  # nothing scrolls inside it
    assert bottom(page, ".rj-next .rj-btn") <= TABLET["height"]
    # a locked run: the button still scrolls to the signatures
    page.unroute_all()
    stored = {"score": 5, "breakdown": []}  # what a locked run carries instead of a new check
    with_flows(page, lambda bundle: bundle["run"].update(locked=True, result=stored))
    open_review(page, judged)

    button = page.get_by_role("button", name="Signatures ↓")
    expect(button).to_be_enabled()
    button.click()
    page.wait_for_function("scrollY > 0")
    down = page.evaluate("scrollY")
    page.get_by_role("button", name="↑ Scoring").click()
    page.wait_for_function("y => scrollY < y", arg=down)


def test_try_it_shows_the_signing_cards_of_the_edit_view_under_the_fold(
    db, context, live_server, page
):
    page = open_designer(context, live_server, page)
    page.get_by_role("button", name="Review and sign").click()
    cards = ["1. Judge signature", "2. Captain"]
    for name in cards:
        expect(page.locator("#jd-preview").get_by_role("heading", name=name)).to_be_visible()
    page.get_by_role("button", name="Try it").click()
    overlay = page.get_by_role("dialog")
    for name in cards:
        expect(overlay.get_by_role("heading", name=name)).not_to_be_in_viewport()
    overlay.get_by_role("button", name="Next: sign →").click()
    for name in cards:
        expect(overlay.get_by_role("heading", name=name)).to_be_in_viewport()
