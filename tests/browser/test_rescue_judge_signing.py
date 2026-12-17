"""Signing on the review page: judge, captain (or a captain who cannot sign), Submit."""

import re

import pytest
from django.conf import settings
from django.test import Client
from playwright.sync_api import expect

from rescue.models import RescueRun
from rescue.tests.judge_views_helpers import LOG, JudgedRun, judge_url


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
    page.goto(judge_url("review", world.stage, world.run))
    expect(page.locator("#judge-app .rj")).to_be_visible()


def judge_signs(page):
    page.locator('[data-in="judgeName"]').fill("Jo Judge")
    page.get_by_role("button", name="Type the name instead").click()
    page.locator('[data-in="judgeTypedText"]').fill("Jo Judge")
    page.get_by_role("button", name="Sign", exact=True).click()
    expect(page.get_by_text("✓ Signed")).to_be_visible()


def open_captain(page):
    page.get_by_role("button", name=re.compile("Hand the tablet to the captain")).click()
    cap = page.locator(".rj-cap")
    expect(cap).to_be_visible()
    expect(cap.locator("[data-score]")).to_have_text(re.compile(r"^-?\d+$"))
    return cap


def test_judge_and_captain_sign_and_submit_locks_the_run(page, judged):
    open_review(page, judged)
    judge_signs(page)
    cap = open_captain(page)
    cap.get_by_role("button", name="✓ I agree").click()
    cap.locator('[data-in="capName"]').fill("Cap Tain")
    cap.get_by_role("button", name="Type the name instead").click()
    cap.locator('[data-in="capTypedText"]').fill("Cap Tain")
    cap.get_by_role("button", name=re.compile("Done")).click()
    expect(page.get_by_text("✓ Agrees")).to_be_visible()

    page.get_by_role("button", name="Submit run").click()
    page.get_by_role("dialog").get_by_role("button", name="Submit run").click()
    expect(page.get_by_text(re.compile("Submitted and locked"))).to_be_visible()
    assert judged.refresh().status == RescueRun.Status.SIGNED


def test_a_captain_who_cannot_sign_is_recorded_by_name_and_reason(page, judged):
    open_review(page, judged)
    judge_signs(page)
    cap = open_captain(page)
    cap.get_by_label("Captain cannot sign").check()
    done = cap.get_by_role("button", name=re.compile("Done"))
    expect(done).to_be_disabled()  # the reason alone is not enough: a name is needed too
    cap.locator('[data-in="capReason"]').fill("Hurt hand")
    cap.locator('[data-in="capName"]').fill("Sam Speaker")
    done.click()
    expect(page.get_by_text("Captain could not sign: Hurt hand")).to_be_visible()

    page.get_by_role("button", name="Submit run").click()
    page.get_by_role("dialog").get_by_role("button", name="Submit run").click()
    expect(page.get_by_text(re.compile("Submitted and locked"))).to_be_visible()
    assert judged.refresh().status == RescueRun.Status.SCORED
