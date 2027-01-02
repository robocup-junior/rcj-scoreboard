"""Browser flow of the team portal: a contact fills two sections (autosave), uploads a PDF, adds
and removes files of a two-file question, hits Submit with required answers missing, completes
them, submits and shares."""

import re

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from core.tests.factories import TeamFactory, TournamentFactory, make_rescue_league
from documents.models import Submission
from documents.tests.factories import DocumentFactory, team_contact
from tests.browser.conftest import shot, sign_in

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"

BLOCKS = [
    {
        "block_id": "b1",
        "title": "Robot",
        "questions": [
            {
                "question_id": "q_kind",
                "type": "choice",
                "max_choices": 1,
                "title": "Team category",
                "required": True,
                "options": [
                    {"key": "junior", "label": "Junior"},
                    {"key": "senior", "label": "Senior"},
                ],
            },
            {
                "question_id": "q_pdf",
                "type": "file",
                "formats": ["pdf"],
                "title": "Team description PDF",
                "required": True,
            },
        ],
    },
    {
        "block_id": "b2",
        "title": "Links",
        "questions": [
            {"question_id": "q_video", "type": "url", "title": "Video link", "required": True},
        ],
    },
    {
        "block_id": "b3",
        "title": "Extras",
        "questions": [{"question_id": "q_extra", "type": "url", "title": "Extra link"}],
    },
    {
        "block_id": "b_files",
        "title": "Files",
        "questions": [
            {"question_id": "q_text", "type": "input", "title": "Story"},
            {
                "question_id": "q_files",
                "type": "file",
                "formats": ["pdf"],
                "max_files": 2,
                "title": "Papers",
            },
        ],
    },
]


def signed_in_context(browser, live_server, user):
    context = browser.new_context(base_url=live_server.url, viewport={"width": 1280, "height": 900})
    context.set_default_timeout(10_000)
    sign_in(context, live_server, user)
    return context


@pytest.fixture
def portal(db):
    tournament = TournamentFactory(is_public=False, name="Portal Open")
    team = TeamFactory(league=make_rescue_league(tournament), name="Wolves")
    document = DocumentFactory(league=team.league, blocks=BLOCKS)
    return tournament, team, document, team_contact(team)


def document_url(tournament, team, document):
    return reverse(
        "portal:document",
        kwargs={"slug": tournament.slug, "team_pk": team.pk, "pk": document.pk},
    )


def test_the_link_box_of_an_answer_follows_the_language(browser, live_server, portal):
    """A browser test: Quill's words are ``content`` in its stylesheet, so the cascade decides."""
    tournament, team, document, contact = portal
    context = signed_in_context(browser, live_server, contact)
    # What base.html loads on a page in another language, with a sign before every text.
    context.add_init_script(
        "gettext = text => '~' + text; pgettext = (_, text) => '~' + text;"
        "ngettext = (one, many, n) => '~' + (n === 1 ? one : many);"
        "interpolate = (text, values) => text.replace(/%\\((\\w+)\\)s/g, (_, key) => values[key]);"
    )
    page = context.new_page()
    page.goto(document_url(tournament, team, document))
    page.locator(".ql-editor").fill("Our robot")
    page.locator(".ql-editor").press("ControlOrMeta+a")
    page.locator("button.ql-link").click()
    box = page.locator(".ql-tooltip")
    expect(box).to_have_attribute("data-mode", "link")
    words = "(node, [part, side]) => getComputedStyle(part ? node.querySelector(part) : node, side).content"
    assert box.evaluate(words, ["", "::before"]) == '"~Enter link:"'
    assert box.evaluate(words, ["a.ql-action", "::after"]) == '"~Save"'
    context.close()


def test_contact_fills_uploads_submits_and_shares(browser, live_server, portal, tmp_path):
    tournament, team, document, contact = portal
    url = document_url(tournament, team, document)
    first = signed_in_context(browser, live_server, contact)
    page1 = first.new_page()
    errors = []
    page1.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page1.on("pageerror", lambda e: errors.append(f"uncaught: {e}"))

    page1.goto(url)
    expect(page1.get_by_role("heading", name="Wolves")).to_be_visible()

    # Section 1: the category, saved by itself.
    page1.get_by_role("button", name="Senior").click()
    expect(page1.locator("[data-save-status]")).to_contain_text("Saved")

    # Section 2, then Submit with the PDF still missing: the dialog lists it and blocks Submit.
    page1.get_by_label("Video link").fill("https://youtu.be/abc")
    page1.get_by_label("Video link").blur()
    expect(page1.locator("[data-save-status]")).to_contain_text("Saved")
    page1.get_by_role("button", name=re.compile("Submit")).click()
    dialog = page1.get_by_role("alertdialog")
    expect(dialog).to_contain_text("Team description PDF")
    expect(dialog.get_by_role("button", name=re.compile("Submit"))).to_be_disabled()
    dialog.get_by_role("link", name=re.compile("Team description PDF")).click()
    expect(dialog).to_have_count(0)

    # Upload the PDF.
    pdf = tmp_path / "team.pdf"
    pdf.write_bytes(PDF)
    page1.locator("#q-q_pdf").set_input_files(str(pdf))
    page1.locator("#block-b1").locator('[data-act="upload"]').click()
    expect(page1.get_by_role("link", name="team.pdf")).to_be_visible()

    # Two files go in one question and one is removed; a written answer has an image button.
    expect(page1.get_by_role("button", name="Insert image")).to_be_visible()
    papers = page1.locator("[data-widget=upload]", has=page1.locator("#q-q_files"))
    for name in ("one.pdf", "two.pdf"):
        path = tmp_path / name
        path.write_bytes(PDF)
        papers.locator("#q-q_files").set_input_files(str(path))
        papers.locator('[data-act="upload"]').click()
        expect(page1.get_by_role("link", name=name)).to_be_visible()
    # The question is full: no picker; one file removed brings it back, the other stays.
    expect(papers.locator("[data-file-picker]")).to_be_hidden()
    expect(page1.locator('[data-outline-item="b_files"]')).to_have_class(re.compile("is-complete"))
    page1.get_by_role("button", name="Remove one.pdf").click()
    expect(page1.get_by_role("link", name="one.pdf")).to_have_count(0)
    expect(page1.get_by_role("link", name="two.pdf")).to_be_visible()
    expect(papers.locator("[data-file-picker]")).to_be_visible()

    # Every answer is in the draft (two contexts saving at once: documents/tests/test_portal_drafts.py).
    submission = Submission.objects.get(document=document, team=team)
    assert submission.answers["q_kind"] == ["senior"]
    assert submission.answers["q_video"] == "https://youtu.be/abc"
    assert submission.submitted_at is None
    assert sorted(f.original_name for f in submission.files.all()) == ["team.pdf", "two.pdf"]

    # Submit now succeeds, with the share tick.
    page1.get_by_role("button", name=re.compile("Submit")).click()
    dialog = page1.get_by_role("alertdialog")
    expect(dialog).to_contain_text("Reviewers see this version once you submit.")
    dialog.get_by_role("button", name=re.compile("^Submit")).click()
    expect(page1.locator("[data-submit-button]")).to_have_text(re.compile("Submitted"))
    submission.refresh_from_db()
    assert submission.submitted_at is not None
    assert submission.versions.count() == 1

    # Share switch.
    share = page1.get_by_role("switch", name="Share with other teams")
    share.check()
    expect(share).to_be_checked()
    page1.wait_for_function("document.querySelector('[data-share]').disabled === false")
    submission.refresh_from_db()
    assert submission.public is True
    assert submission.versions.count() == 1

    # A later edit shows as unsubmitted changes, not a new version.
    page1.get_by_label("Extra link").fill("https://example.org/other")
    page1.get_by_label("Extra link").blur()
    expect(page1.locator("[data-save-status]")).to_contain_text("Saved")
    submission.refresh_from_db()
    assert submission.versions.count() == 1
    assert errors == [], f"browser console errors: {errors}"
    first.close()


def test_a_contact_works_in_german(browser, live_server, portal, tmp_path):
    tournament, team, document, contact = portal
    context = browser.new_context(
        base_url=live_server.url, viewport={"width": 1280, "height": 900}, locale="de-DE"
    )
    context.set_default_timeout(10_000)
    sign_in(context, live_server, contact)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(document_url(tournament, team, document))
    expect(page.locator("html")).to_have_attribute("lang", "de")
    page.get_by_role("button", name="Senior").click()
    expect(page.locator("[data-save-status]")).to_contain_text("Gespeichert um")
    shot(page, "german-team-document")
    page.get_by_role("button", name=re.compile("Abgeben")).click()
    expect(page.get_by_role("alertdialog")).to_contain_text(
        "Pflichtfragen haben noch keine Antwort"
    )
    shot(page, "german-team-submit")
    base = page.url.split("/document")[0]
    for name in ("", "/documents/", "/files/"):
        page.goto(base.rstrip("/") + (name or "/"))
        expect(page.locator("html")).to_have_attribute("lang", "de")
        shot(page, f"german-team-{name.strip('/') or 'home'}")
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(base.rstrip("/") + "/")
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    shot(page, "german-team-phone")
    assert errors == []
    context.close()
