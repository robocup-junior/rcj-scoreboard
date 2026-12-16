"""Browser flow of the review UI: a reviewer-only user lands on My reviews, scores in the two-pane
page (autosave, offline retry, comment, number keys, Submit pop-up), phones get tabs, a team's
resubmission marks the review Changed, a conflict leaves the list; a host opens a team from Status,
sees every reviewer's scores and comments, reopens a review and clears a conflict."""

import json
import re

import pytest
from django.conf import settings
from django.test import Client
from playwright.sync_api import expect

from core.tests.factories import TeamFactory, TournamentFactory, make_rescue_league
from documents.models import Review, Submission
from documents.submit import submit
from documents.tests.factories import (
    DocumentFactory,
    ReviewBlockFactory,
    ReviewQuestionFactory,
    SubmissionFileFactory,
    team_contact,
)
from tests.helpers import make_caller

PDF = (
    b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
    b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
    b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 200]>>endobj\n"
    b"trailer<</Root 1 0 R>>\n%%EOF\n"
)
LONG = "".join(
    f"<p>Paragraph {i}: the robot follows the line with five sensors.</p>" for i in range(80)
)
BLOCKS = [
    {
        "block_id": "b_robot",
        "title": "Robot",
        "questions": [{"question_id": "q_text", "type": "input", "title": "Describe the robot"}],
    },
    {
        "block_id": "b_poster",
        "title": "Poster",
        "questions": [
            {"question_id": "q_pdf", "type": "file", "formats": ["pdf"], "title": "Poster"}
        ],
    },
]
LEVELS = [
    {"points": 1, "to": 3, "description": "Weak: hard to follow"},
    {"points": 4, "to": 6, "description": "Strong: clear and complete"},
]
TEAMS = ["Alpha", "Beta", "Gamma"]


def sign_in(browser, live_server, user, **options):
    context = browser.new_context(
        base_url=live_server.url, viewport={"width": 1280, "height": 900}, **options
    )
    context.set_default_timeout(10_000)
    client = Client()
    client.force_login(user)
    context.add_cookies(
        [
            {
                "name": settings.SESSION_COOKIE_NAME,
                "value": client.cookies[settings.SESSION_COOKIE_NAME].value,
                "url": live_server.url,
            }
        ]
    )
    return context


@pytest.fixture
def world(db):
    tournament = TournamentFactory(is_public=False, name="Review Open")
    league = make_rescue_league(tournament)
    document = DocumentFactory(league=league, name="TDP", requirement="required", blocks=BLOCKS)
    robot = ReviewBlockFactory(document=document, title="Robot", order=1)
    poster = ReviewBlockFactory(document=document, title="Poster", order=2)
    q_design = ReviewQuestionFactory(review_block=robot, title="Design", levels=LEVELS, order=1)
    q_code = ReviewQuestionFactory(review_block=robot, title="Code", order=2)
    # A 0-10 scale: the two-digit key press (1 then 0).
    q_ten = ReviewQuestionFactory(
        review_block=poster, title="Layout", scale_least=0, scale_most=10, order=1
    )
    teams = []
    for name in TEAMS:
        team = TeamFactory(league=league, name=name)
        submission = Submission.objects.create(
            team=team, document=document, answers={"q_text": LONG}
        )
        SubmissionFileFactory(
            submission=submission,
            question_id="q_pdf",
            original_name="poster.pdf",
            file__filename="poster.pdf",
            file__data=PDF,
        )
        assert not submit(submission, None).missing
        teams.append(team)
    return {
        "tournament": tournament,
        "league": league,
        "document": document,
        "teams": teams,
        "questions": (q_design, q_code, q_ten),
        "reviewer": make_caller("rescue.reviewer", tournament),
        "other": make_caller("rescue.reviewer", tournament),
        "host": make_caller("host", tournament),
    }


def review_url(world, team, page="team"):
    from django.urls import reverse

    name = "review_team" if page == "team" else f"review_{page}"
    return reverse(
        f"documents:{name}",
        kwargs={
            "slug": world["tournament"].slug,
            "abbrev": world["league"].abbrev,
            "pk": world["document"].pk,
            "team_pk": team.pk,
        },
    )


def score(page, question, points):
    page.locator(
        f'.review-question[data-question="{question.pk}"] '
        f'.score-opt:has(.score-num:text-is("{points}"))'
    ).click()


def status(page):
    return page.locator("[data-autosave-status]")


def test_reviewer_scores_on_desktop(browser, live_server, world):
    context = sign_in(browser, live_server, world["reviewer"])
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    q_design, q_code, q_ten = world["questions"]

    # The home page says how many reviews wait and links to My reviews (the post-login redirect to
    # it is covered by core's landing tests); "Next to review" opens the first team. From a page
    # of the site, so `/` stays Home instead of landing in the reviewer's one tournament.
    page.goto("/", referer=f"{live_server.url}/")
    page.get_by_role("link", name=re.compile("You have 3 reviews to do")).click()
    expect(page).to_have_url(re.compile(r"/documents/my-reviews/"))
    expect(page.get_by_text("Not started").first).to_be_visible()
    page.get_by_role("link", name="Next to review").click()
    expect(page.get_by_role("heading", name=re.compile("Alpha"))).to_be_visible()

    # Both panes scroll on their own; the page does not move.
    doc = page.locator('[data-pane="document"]')
    scores = page.locator('[data-pane="scores"]')
    expect(doc.locator(".review-doc-block").last).to_be_visible()
    doc.evaluate("el => el.scrollTo({ top: 400, behavior: 'instant' })")
    assert doc.evaluate("el => el.scrollTop") > 100
    assert scores.evaluate("el => el.scrollTop") == 0
    assert page.evaluate("window.scrollY") == 0

    # Hover shows the range description; the switch hides the legend and is remembered.
    first = page.locator(f'.review-question[data-question="{q_design.pk}"] .score-opt').first
    first.hover()
    assert "Weak" in first.get_attribute("data-range")
    legend = page.locator(f'.review-question[data-question="{q_design.pk}"] .score-legend')
    expect(legend).to_be_visible()
    page.get_by_label("Show all range descriptions").uncheck()
    expect(legend).to_be_hidden()
    page.reload()
    expect(page.get_by_label("Show all range descriptions")).not_to_be_checked()
    page.get_by_label("Show all range descriptions").check()

    # Drag the divider; the position is kept over a reload.
    divider = page.locator("[data-divider]")
    box = divider.bounding_box()
    page.mouse.move(box["x"] + 4, box["y"] + 40)
    page.mouse.down()
    page.mouse.move(box["x"] - 220, box["y"] + 40, steps=5)
    page.mouse.up()
    moved = int(divider.get_attribute("aria-valuenow"))
    page.reload()
    assert abs(int(page.locator("[data-divider]").get_attribute("aria-valuenow")) - moved) <= 2

    # Focusing a rubric block scrolls the document pane to the section of the same name.
    doc.evaluate("el => el.scrollTo({ top: 0, behavior: 'instant' })")
    page.locator(f'.review-question[data-question="{q_ten.pk}"] input').first.focus()
    page.wait_for_function(
        "document.querySelector('[data-pane=document]').scrollTop > 300", timeout=5000
    )

    # Clicks save at once.
    score(page, q_design, 5)
    expect(status(page)).to_have_text("Saved")
    expect(page.get_by_text("1 of 3 scored")).to_be_visible()

    # Offline: kept and retried; back online: saved.
    context.set_offline(True)
    score(page, q_code, 4)
    expect(status(page)).to_have_text("Not saved, retrying…")
    context.set_offline(False)
    expect(status(page)).to_have_text("Saved", timeout=30_000)

    # A comment saves; the number keys score (1 then 0 makes 10 on the 0-10 scale).
    comment = page.locator("[data-review-comment]").first
    comment.fill("Clear diagrams, thin tests.")
    comment.blur()
    expect(status(page)).to_have_text("Saved")
    page.locator(f'.review-question[data-question="{q_ten.pk}"] input').first.focus()
    page.keyboard.press("1")
    page.keyboard.press("0")
    expect(status(page)).to_have_text("Saved")
    expect(
        page.locator(f'.review-question[data-question="{q_ten.pk}"] input:checked')
    ).to_have_value("10")
    review = Review.objects.get(reviewer=world["reviewer"], submission__team=world["teams"][0])
    assert review.scores[str(q_ten.pk)] == 10
    assert review.comments[str(q_design.review_block_id)] == "Clear diagrams, thin tests."

    # Submit with a required question missing: the pop-up lists it with a jump link.
    page.locator(f'.review-question[data-question="{q_code.pk}"] [data-score-reset]').click()
    expect(status(page)).to_have_text("Saved")
    page.get_by_role("button", name="Submit and next team").click()
    dialog = page.locator("dialog[open]")
    expect(dialog.get_by_text("Required questions are not scored")).to_be_visible()
    dialog.get_by_role("link", name=re.compile("Code")).click()
    expect(page.locator("dialog[open]")).to_have_count(0)

    # Complete it, then Submit and next team lands on the next team.
    score(page, q_code, 6)
    expect(status(page)).to_have_text("Saved")
    page.get_by_role("button", name="Submit and next team").click()
    page.locator("dialog[open]").get_by_role("button", name="Submit", exact=True).click()
    expect(page.get_by_role("heading", name=re.compile("Beta"))).to_be_visible()
    assert Review.objects.get(
        reviewer=world["reviewer"], submission__team=world["teams"][0]
    ).submitted_at
    assert errors == []


def test_phone_tabs_keep_their_scroll_and_the_bar_fits(browser, live_server, world):
    context = sign_in(browser, live_server, world["reviewer"])
    page = context.new_page()
    page.set_viewport_size({"width": 600, "height": 800})
    page.goto(review_url(world, world["teams"][0]))
    tabs = page.get_by_role("tablist")
    expect(tabs.get_by_role("tab", name="Document")).to_have_attribute("aria-selected", "true")
    page.evaluate("window.scrollTo({ top: 500, behavior: 'instant' })")
    tabs.get_by_role("tab", name="Scores").click()
    expect(page.locator("[data-review-progress]")).to_have_text("0 of 3 scored")
    assert page.evaluate("window.scrollY") == 0
    tabs.get_by_role("tab", name="Document").click()
    assert page.evaluate("window.scrollY") > 300
    # The page is never wider than the screen, with the test-mode strip in the top bar too.
    assert page.evaluate("document.documentElement.scrollWidth") <= 600
    page.set_viewport_size({"width": 390, "height": 800})
    for url in (
        review_url(world, world["teams"][0]),
        "/t/" + world["tournament"].slug + "/documents/my-reviews/",
    ):
        page.goto(url)
        assert page.evaluate("document.documentElement.scrollWidth") <= 390


def test_resubmission_shows_changed_and_a_conflict_leaves_the_list(browser, live_server, world):
    context = sign_in(browser, live_server, world["reviewer"])
    page = context.new_page()
    q_design, q_code, q_ten = world["questions"]
    alpha, beta, _ = world["teams"]
    page.goto(review_url(world, alpha))
    score(page, q_design, 5)
    expect(status(page)).to_have_text("Saved")

    # The team (a second browser context) changes the Robot section and submits again.
    contact = team_contact(alpha)
    team_context = sign_in(browser, live_server, contact)
    team_page = team_context.new_page()
    base = f"/t/{world['tournament'].slug}/team/{alpha.pk}/documents/{world['document'].pk}/"
    team_page.goto(base)
    token = next(c["value"] for c in team_context.cookies() if c["name"] == "csrftoken")
    headers = {"X-CSRFToken": token, "Content-Type": "application/json"}
    body = json.dumps({"question_id": "q_text", "value": "<p>A rebuilt robot.</p>"})
    assert team_page.request.post(base + "answer/", data=body, headers=headers).ok
    assert team_page.request.post(base + "submit/", data="{}", headers=headers).ok

    page.goto(f"/t/{world['tournament'].slug}/documents/my-reviews/")
    row = page.locator("tr", has_text="Alpha")
    expect(row.get_by_text("Changed")).to_be_visible()
    row.get_by_role("link", name="Continue").click()
    expect(page.locator(".review-doc-block.is-changed")).to_have_count(1)
    expect(page.locator(".review-doc-block.is-changed")).to_contain_text("Robot")
    score(page, q_code, 4)
    score(page, q_ten, 7)
    expect(status(page)).to_have_text("Saved")
    page.get_by_role("button", name="Submit", exact=True).click()
    page.locator("dialog[open]").get_by_role("button", name="Submit", exact=True).click()
    page.wait_for_load_state()
    expect(page.locator(".review-doc-block.is-changed")).to_have_count(0)

    # Declaring a conflict takes the team off the list.
    page.goto(review_url(world, beta))
    page.get_by_role("button", name="I have a conflict with this team").click()
    page.get_by_label(re.compile("Why")).fill("I mentor this team.")
    page.get_by_role("button", name="Declare conflict").click()
    page.goto(f"/t/{world['tournament'].slug}/documents/my-reviews/")
    expect(page.locator("tr", has_text="Beta")).to_have_count(0)


def test_host_opens_a_team_reopens_and_clears_a_conflict(browser, live_server, world):
    alpha, beta, _ = world["teams"]
    q_design, q_code, q_ten = world["questions"]
    slug = world["tournament"].slug
    # Alpha: the first reviewer submitted with a comment. Beta: the second declared a conflict.
    reviewer_page = sign_in(browser, live_server, world["reviewer"]).new_page()
    reviewer_page.goto(review_url(world, alpha))
    for question, points in ((q_design, 5), (q_code, 4), (q_ten, 8)):
        score(reviewer_page, question, points)
        expect(status(reviewer_page)).to_have_text("Saved")
    comment = reviewer_page.locator("[data-review-comment='overall']")
    comment.fill("Solid work.")
    comment.blur()
    expect(status(reviewer_page)).to_have_text("Saved")
    reviewer_page.get_by_role("button", name="Submit", exact=True).click()
    reviewer_page.locator("dialog[open]").get_by_role("button", name="Submit", exact=True).click()
    expect(reviewer_page.get_by_text("A submitted review can no longer be changed")).to_be_visible()
    reviewer_page.get_by_role("button", name=re.compile("Ask an organizer to reopen")).click()
    expect(reviewer_page.get_by_text("Reopen requested")).to_be_visible()

    other_page = sign_in(browser, live_server, world["other"]).new_page()
    other_page.goto(review_url(world, beta))
    other_page.get_by_role("button", name="I have a conflict with this team").click()
    other_page.get_by_label(re.compile("Why")).fill("Same school.")
    other_page.get_by_role("button", name="Declare conflict").click()

    host = sign_in(browser, live_server, world["host"]).new_page()
    host.goto(f"/t/{slug}/documents/status/")
    expect(host.get_by_text("Reopen requested").first).to_be_visible()
    expect(host.get_by_text("Conflict declared").first).to_be_visible()
    host.get_by_role("link", name=re.compile("Open Alpha")).click()
    expect(host.get_by_text("Solid work.")).to_be_visible()
    expect(host.get_by_text("Read only")).to_be_visible()
    host.get_by_role("link", name="Status").first.click()

    # Clear the declared conflict, reopen the submitted review.
    host.locator("li", has_text="Conflict declared").get_by_role(
        "button", name="Clear conflict"
    ).click()
    expect(host.get_by_text("Conflict declared")).to_have_count(0)
    host.get_by_role("button", name="Reopen review").first.click()
    host.locator("dialog[open]").get_by_role("button", name="Reopen review").click()
    expect(host.get_by_role("button", name="Reopen review")).to_have_count(0)
    review = Review.objects.get(reviewer=world["reviewer"], submission__team=alpha)
    assert review.submitted_at is None and review.reopened_at is not None


def test_a_refused_score_is_marked_red_until_it_changes(browser, live_server, world):
    q_code = world["questions"][1]
    page = sign_in(browser, live_server, world["reviewer"]).new_page()
    page.goto(review_url(world, world["teams"][0]))
    # An organizer narrows the scale while the page is open: 6 is no longer a valid score.
    q_code.scale_most = 3
    q_code.save()
    score(page, q_code, 6)
    bar = page.locator(f'.review-question[data-question="{q_code.pk}"] .score-bar')
    expect(bar).to_have_class(re.compile("is-invalid"))
    expect(page.locator("[data-score-error]")).to_contain_text("Score must be between")
    expect(status(page)).to_contain_text("Not saved")
    score(page, q_code, 2)
    expect(bar).not_to_have_class(re.compile("is-invalid"))
    expect(page.locator("[data-score-error]")).to_have_count(0)
    expect(status(page)).to_have_text("Saved")
