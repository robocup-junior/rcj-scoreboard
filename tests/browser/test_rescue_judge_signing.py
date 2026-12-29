"""Signing on the review page: judge, captain (or a captain who cannot sign), Submit."""

import re

import pytest
from django.conf import settings
from django.test import Client
from playwright.sync_api import expect

from rescue.models import RescueRun
from rescue.tests.judge_views_helpers import LOG, JudgedRun, judge_url
from tests.browser.judge_pages import new_run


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


NUMBER = re.compile(r"^-?\d+$")
PREVIEW = "**/judge/preview/"


def hand_over(page):
    page.get_by_role("button", name=re.compile("Hand the tablet to the captain")).click()
    cap = page.locator(".rj-cap")
    expect(cap).to_be_visible()
    return cap


def open_captain(page):
    cap = hand_over(page)
    expect(cap.locator("[data-score]")).to_have_text(NUMBER)
    return cap


def captain_agrees(cap):
    cap.get_by_role("button", name="✓ I agree").click()
    cap.locator('[data-in="capName"]').fill("Cap Tain")
    cap.get_by_role("button", name="Type the name instead").click()
    cap.locator('[data-in="capTypedText"]').fill("Cap Tain")


def sign_request(page):
    return page.expect_request(lambda r: r.method == "POST" and r.url.endswith("/judge/sign/"))


def test_judge_and_captain_sign_submit_locks_and_a_locked_run_shows_the_stored_score(page, judged):
    # a captain who cannot sign, a name composed by an input method, a stored score to be replaced
    """Japanese, Chinese and Korean input methods lose the composition when the field is replaced."""
    open_review(page, judged)
    page.get_by_role("button", name="Type the name instead").click()
    page.locator('[data-in="judgeTypedText"]').fill("Jo Judge")
    sign = page.get_by_role("button", name="Sign", exact=True)
    expect(sign).to_be_disabled()
    field = page.locator('[data-in="judgeName"]')
    field.evaluate(
        """(n) => {
          window.field = n;
          n.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true }));
          n.value = 'やま';
          n.dispatchEvent(new InputEvent('input', { bubbles: true, isComposing: true }));
        }"""
    )
    assert page.evaluate("window.field.isConnected")
    expect(sign).to_be_enabled()  # the button follows the text without a redraw
    field.dispatch_event("compositionend")
    assert not page.evaluate("window.field.isConnected")
    expect(field).to_have_value("やま")
    rows = [{"label": f"Row {i}", "value": i} for i in range(1, 13)]
    shown = judged.seen()  # Sign checks the score and time: only the rows and the note are made up

    def reply(route):
        route.fulfill(json={**shown, "stored": 120, "breakdown": rows})

    page.route(PREVIEW, reply)
    page.reload()
    note = f"Stored score: 120. Submit replaces it with {shown['score']}."
    expect(page.locator(".rj-scorecard")).to_contain_text(note)
    judge_signs(page)
    cap = open_captain(page)
    expect(cap).to_contain_text(note)
    expect(cap.locator("ol li")).to_have_count(12)  # every row of the breakdown
    cap.get_by_label("Captain cannot sign").check()
    done = cap.get_by_role("button", name=re.compile("Done"))
    expect(done).to_be_disabled()
    cap.locator('[data-in="capReason"]').fill("Hurt hand")
    expect(done).to_be_disabled()  # the reason alone is not enough: a name is needed too
    cap.locator('[data-in="capName"]').fill("Sam Speaker")
    expect(done).to_be_enabled()
    with sign_request(page) as sent:
        done.click()
    body = sent.value.post_data_json
    assert (body["name"], body["cannot_sign_reason"]) == ("Sam Speaker", "Hurt hand")
    expect(page.get_by_text("Captain could not sign: Hurt hand")).to_be_visible()
    # both sign and Submit locks the run
    page.unroute(PREVIEW)
    new_run(judged, LOG)
    open_review(page, judged)
    judge_signs(page)
    cap = open_captain(page)
    expect(cap.locator("ol")).to_have_count(0)  # no ticked node: no list, not an empty one
    captain_agrees(cap)
    cap.get_by_role("button", name="Cancel").click()  # nothing of the answer is kept
    cap = open_captain(page)
    expect(cap.get_by_role("button", name=re.compile("Done"))).to_be_disabled()
    expect(cap.locator('[data-in="capName"]')).to_have_value("")
    captain_agrees(cap)
    with sign_request(page) as sent:
        cap.get_by_role("button", name=re.compile("Done")).click()
    assert sent.value.post_data_json["name"] == "Cap Tain"
    expect(page.get_by_text("✓ Agrees")).to_be_visible()

    page.get_by_role("button", name="Submit run").click()
    page.get_by_role("dialog").get_by_role("button", name="Submit run").click()
    expect(page.get_by_text(re.compile("Submitted and locked"))).to_be_visible()
    assert judged.refresh().status == RescueRun.Status.SIGNED
    # a locked run asks for no new score
    new_run(judged, LOG)
    run = judged.refresh()
    run.status, run.score, run.time_seconds = RescueRun.Status.NO_SHOW, 0, 480
    run.judge_log = {}  # a No show holds no time: the stored result does
    run.save()
    asked = []
    page.on("request", lambda r: asked.append(r.url) if "/judge/preview/" in r.url else None)
    open_review(page, judged)
    expect(page.locator("[data-score]").first).to_have_text("0")
    expect(page.get_by_text("Stored result")).to_be_visible()
    assert asked == []
    expect(page.locator(".rj-time", has_text="08:00")).to_be_visible()
    # a reopened typed score reaches Review without a clock or an entry
    new_run(judged, None)
    run = judged.refresh()
    run.status, run.score = RescueRun.Status.RUNNING, 120
    run.judge_log = {"v": 2, "hand_scored": True, "start": {"advanced": True}}
    run.save()
    page.goto(judge_url("scoring", judged.stage, run))
    page.get_by_role("link", name=re.compile("Review and sign")).click()
    expect(page.locator("[data-score]").first).to_have_text("120")


#: How the score check fails, and what the captain is told.
FAILURES = [
    (lambda route: route.abort(), "Could not reach the server"),  # offline
    (lambda route: route.fulfill(status=500, body=""), "That did not work"),
]


def failing_once(fails):
    failed = []

    def handler(route):
        if failed:
            return route.continue_()
        failed.append(route.request.url)
        return fails(route)

    return handler


@pytest.mark.console_errors_ok("the score check is made to fail")
def test_the_captain_waits_for_the_servers_score_and_can_check_again_when_it_fails(page, judged):
    open_review(page, judged)
    judge_signs(page)
    expect(page.locator("[data-score]").first).to_have_text(NUMBER)
    held = []
    page.route(
        PREVIEW, lambda route: held.append(route)
    )  # the answer is held back until the test lets it through
    cap = hand_over(page)
    captain_agrees(cap)  # every field typed redraws the screen
    done = cap.get_by_role("button", name=re.compile("Done"))
    expect(cap.locator("[data-score]")).to_have_text("…")
    expect(cap.get_by_text("Checking the score")).to_be_visible()
    expect(done).to_be_disabled()

    for _ in range(100):  # at most 5 s
        if held:
            break
        page.wait_for_timeout(50)
    assert held, "the score check was never sent"
    held[0].continue_()
    expect(cap.locator("[data-score]")).to_have_text(NUMBER)
    expect(done).to_be_enabled()
    page.unroute(PREVIEW)
    for fails, message in FAILURES:
        new_run(judged, LOG)
        open_review(page, judged)
        judge_signs(page)
        expect(page.locator("[data-score]").first).to_have_text(NUMBER)
        page.route(PREVIEW, failing_once(fails))
        cap = hand_over(page)
        expect(cap.get_by_role("alert")).to_contain_text(message)
        expect(cap.locator("[data-score]")).to_have_text(
            "\u2013"
        )  # a dash: no number the server did not check
        captain_agrees(cap)
        done = cap.get_by_role("button", name=re.compile("Done"))
        expect(done).to_be_disabled()  # everything is filled in; only the check is missing

        cap.get_by_role("button", name="Check again").click()
        expect(cap.locator("[data-score]")).to_have_text(NUMBER)
        expect(cap.get_by_role("alert")).to_have_count(0)
        expect(done).to_be_enabled()
        page.unroute(PREVIEW)
