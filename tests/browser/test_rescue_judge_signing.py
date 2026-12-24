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


def test_judge_and_captain_sign_and_submit_locks_the_run(page, judged):
    open_review(page, judged)
    judge_signs(page)
    cap = open_captain(page)
    captain_agrees(cap)
    with sign_request(page) as sent:
        cap.get_by_role("button", name=re.compile("Done")).click()
    assert sent.value.post_data_json["name"] == "Cap Tain"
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


def test_a_locked_run_shows_the_stored_score_and_asks_for_no_new_one(page, judged):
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


def test_the_captain_reads_that_submit_replaces_a_stored_score(page, judged):
    reply = {"score": 78, "stored": 120, "breakdown": []}
    page.route(PREVIEW, lambda route: route.fulfill(json=reply))
    open_review(page, judged)
    note = "Stored score: 120. Submit replaces it with 78."
    expect(page.locator(".rj-scorecard")).to_contain_text(note)
    judge_signs(page)
    captain = open_captain(page)
    expect(captain).to_contain_text(note)
    expect(captain.locator("ol")).to_have_count(0)  # no ticked node: no list, not an empty one


def test_a_name_being_composed_is_not_redrawn_under_the_keyboard(page, judged):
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


def test_the_captain_reads_every_row_of_the_breakdown(page, judged):
    rows = [{"label": f"Row {i}", "value": i} for i in range(1, 13)]
    page.route(PREVIEW, lambda route: route.fulfill(json={"score": 78, "breakdown": rows}))
    open_review(page, judged)
    judge_signs(page)
    expect(open_captain(page).locator("ol li")).to_have_count(12)


def test_the_captain_reads_a_pending_mark_while_the_server_checks_never_an_earlier_number(
    page, judged
):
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


@pytest.mark.console_errors_ok("the score check is made to fail once")
@pytest.mark.parametrize(
    ("fails", "message"),
    [
        (lambda route: route.abort(), "Could not reach the server"),
        (lambda route: route.fulfill(status=500, body=""), "That did not work"),
    ],
    ids=["offline", "server error"],
)
def test_a_failed_score_check_is_said_and_check_again_lets_the_captain_finish(
    page, judged, fails, message
):
    open_review(page, judged)
    judge_signs(page)
    expect(page.locator("[data-score]").first).to_have_text(NUMBER)
    failed = []

    def once(route):
        if failed:
            return route.continue_()
        failed.append(route.request.url)
        return fails(route)

    page.route(PREVIEW, once)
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
