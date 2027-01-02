"""Signing on the review page: judge, captain (or a captain who cannot sign) under it, Submit."""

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
    page.get_by_role("button", name="Type the name instead").first.click()
    page.locator('[data-in="judgeTypedText"]').fill("Jo Judge")
    page.get_by_role("button", name="Sign", exact=True).click()
    expect(page.get_by_text("✓ Signed")).to_be_visible()


NUMBER = re.compile(r"^-?\d+$")
PREVIEW = "**/judge/preview/"


def captain(page):
    return page.locator(".rj-captain")


def score(page):
    return page.locator("[data-score]")


#: The dark pixels of a signature pad.
INK = """c => c.getContext('2d').getImageData(0, 0, c.width, c.height).data
    .filter((v, i) => i % 4 === 0 && v < 128).length"""


def pad(page, role):
    return page.locator(f'canvas[data-pad="{role}"]')


#: The width of what is drawn on a pad over its height, in CSS px; a frame later, once it was painted at its size.
SHAPE = """c => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => {
    const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data, xs = [], ys = [];
    for (let i = 0; i < d.length; i += 4) if (d[i] < 128) { xs.push((i / 4) % c.width); ys.push(Math.floor(i / 4 / c.width)); }
    const box = c.getBoundingClientRect();
    const span = (v) => v.reduce((m, x) => Math.max(m, x), 0) - v.reduce((m, x) => Math.min(m, x), 1e9);
    done((span(xs) * box.width / c.width) / (span(ys) * box.height / c.height));
})))"""


def drawn(page, role):
    return pad(page, role).evaluate(SHAPE)


def box_of(page, role):
    return pad(page, role).bounding_box()


def centre(locator):
    locator.evaluate("e => e.scrollIntoView({block: 'center', behavior: 'instant'})")


def draw(page, role):
    box = pad(page, role).bounding_box()
    page.mouse.move(box["x"] + 40, box["y"] + 60)
    page.mouse.down()
    page.mouse.move(box["x"] + 190, box["y"] + 100, steps=8)
    page.mouse.up()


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
    expect(score(page)).to_have_text(NUMBER)  # its reply draws the page: not under the composition
    page.get_by_role("button", name="Type the name instead").first.click()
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
    expect(field).to_have_value("やま")
    rows = [{"label": f"Row {i}", "value": i} for i in range(1, 13)]
    shown = judged.seen()  # Sign checks the score and time: only the rows and the note are made up

    def reply(route):
        route.fulfill(json={**shown, "stored": 120, "breakdown": rows})

    page.route(PREVIEW, reply)
    page.reload()
    note = f"Stored score: 120. Submit replaces it with {shown['score']}."
    expect(page.locator(".rj-scorecard")).to_contain_text(note)
    expect(page.locator(".rj-scorecard .rj-lines tr")).to_have_count(12)  # every row
    cap = captain(page)
    done = cap.locator('[data-a="captain-sign"]')
    cap.get_by_label("Captain cannot sign").check()
    cap.locator('[data-in="capReason"]').fill("Hurt hand")
    expect(done).to_be_disabled()  # the reason alone is not enough: a name is needed too
    cap.locator('[data-in="capName"]').fill("Sam Speaker")
    expect(done).to_be_disabled()  # and the judge signs first
    expect(cap.get_by_text("The judge signs first.")).to_be_visible()
    judge_signs(page)
    expect(done).to_be_enabled()
    with sign_request(page) as sent:
        done.click()
    body = sent.value.post_data_json
    assert (body["name"], body["cannot_sign_reason"]) == ("Sam Speaker", "Hurt hand")
    expect(page.get_by_text("Captain could not sign: Hurt hand")).to_be_visible()
    # a correction clears the answer and the drawing that were given to the earlier entries
    page.unroute(PREVIEW)
    new_run(judged, LOG)
    open_review(page, judged)
    judge_signs(page)
    expect(score(page)).to_have_text(NUMBER)
    cap = captain(page)
    done = cap.locator('[data-a="captain-sign"]')
    cap.locator('[data-in="capName"]').fill("Cap Tain")
    cap.get_by_role("button", name="✕ I do not agree").click()
    cap.locator('[data-in="capComment"]').fill("One more bump")
    draw(page, "captain")
    expect(done).to_be_enabled()
    page.locator(".rj-grp", has_text="Time").get_by_role("button", name="Edit").click()
    page.get_by_label("Run time, mm:ss").fill("01:23")
    page.get_by_label("Run time, mm:ss").press("Enter")
    expect(cap.get_by_role("status")).to_contain_text("captain's answer was cleared")
    expect(cap.locator('[data-in="capName"]')).to_have_value("")
    expect(cap.locator('[data-in="capComment"]')).to_have_value("")
    expect(cap.get_by_role("button", name="✕ I do not agree")).to_have_attribute(
        "aria-pressed", "false"
    )
    assert pad(page, "captain").evaluate(INK) == 0
    expect(score(page)).to_have_text(NUMBER)
    captain_agrees(cap)
    with sign_request(page) as sent:
        done.click()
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
    held = []
    page.route(
        PREVIEW, lambda route: held.append(route)
    )  # the answer is held back until the test lets it through
    open_review(page, judged)
    judge_signs(page)
    cap = captain(page)
    captain_agrees(cap)
    done = cap.locator('[data-a="captain-sign"]')
    expect(score(page)).to_have_text("…")
    expect(cap.get_by_text("Checking the score")).to_be_visible()
    expect(done).to_be_disabled()

    for _ in range(100):  # at most 5 s
        if held:
            break
        page.wait_for_timeout(50)
    assert held, "the score check was never sent"
    held[0].continue_()
    expect(score(page)).to_have_text(NUMBER)
    expect(done).to_be_enabled()
    page.unroute(PREVIEW)
    for fails, message in FAILURES:
        new_run(judged, LOG)
        page.route(PREVIEW, failing_once(fails))
        open_review(page, judged)
        judge_signs(page)
        expect(page.get_by_role("alert")).to_contain_text(message)
        expect(score(page)).to_have_text("\u2013")  # a dash: no number the server did not check
        cap = captain(page)
        captain_agrees(cap)
        done = cap.locator('[data-a="captain-sign"]')
        expect(done).to_be_disabled()  # everything is filled in; only the check is missing

        page.get_by_role("button", name="Check again").click()
        expect(score(page)).to_have_text(NUMBER)
        expect(page.get_by_role("alert")).to_have_count(0)
        expect(done).to_be_enabled()
        page.unroute(PREVIEW)


def test_typing_tapping_and_drawing_never_move_the_page(page, judged):
    """Every frame is sampled: a redraw that scrolls away and back is seen. Both pads keep their strokes."""
    # tall enough that the page, before it is laid out, fits the window: the browser then drops the scroll
    page.set_viewport_size({"width": 1000, "height": 1900})
    page.emulate_media(reduced_motion="no-preference")  # the page scrolls smoothly, as on a tablet
    open_review(page, judged)
    expect(score(page)).to_have_text(NUMBER)

    def steady(action):
        page.evaluate(
            """() => { const ys = (window.ys = [scrollY]);
              const f = () => { if (window.ys === ys) { ys.push(scrollY); requestAnimationFrame(f); } }; f(); }"""
        )
        action()
        page.wait_for_timeout(300)  # longer than a smooth scroll back takes to leave its start
        ys = page.evaluate("window.ys")
        assert set(ys) == {ys[0]} and ys[0] > 0, sorted(set(ys))

    page.get_by_role("button", name="Next: sign →").click()
    page.wait_for_timeout(1000)  # its own smooth scroll, which stays
    name = page.locator('[data-in="judgeName"]')
    steady(lambda: name.press_sequentially("Jo Judge", delay=30))
    for label in ["Type the name instead", "Draw the signature instead"]:
        steady(page.get_by_role("button", name=label).first.click)
    steady(lambda: draw(page, "judge"))
    assert pad(page, "judge").evaluate(INK)
    steady(page.get_by_role("button", name="Clear").first.click)
    steady(lambda: draw(page, "judge"))
    # both pads keep their strokes through a redraw
    centre(pad(page, "captain"))
    draw(page, "captain")
    page.get_by_role("button", name="✓ I agree").click()
    assert pad(page, "judge").evaluate(INK) and pad(page, "captain").evaluate(INK)

    # a tablet held sideways: the two cards side by side; turned, one under the other, the drawings whole
    cards = page.locator(".rj-sigs > .rj-card")
    for width, height, narrowest in ((1024, 768, 440), (1180, 820, 520)):
        page.set_viewport_size({"width": width, "height": height})
        judge, cap = box_of(page, "judge"), box_of(page, "captain")
        left, right = cards.nth(0).bounding_box(), cards.nth(1).bounding_box()
        assert left["y"] == right["y"] and left["x"] + left["width"] < right["x"], (left, right)
        assert abs(left["width"] - right["width"]) < 1, (left, right)
        assert judge["height"] == cap["height"] and min(judge["width"], cap["width"]) >= narrowest
    wide = {role: drawn(page, role) for role in ("judge", "captain")}
    page.set_viewport_size({"width": 820, "height": 1180})
    for role, shape in wide.items():
        expect(pad(page, role)).to_be_attached()
        assert drawn(page, role) == pytest.approx(shape, rel=0.1), role  # not stretched
    assert box_of(page, "judge")["y"] < box_of(page, "captain")["y"]
