"""Browser flow of the team portal: a contact fills two sections (autosave), uploads a PDF, hits
Submit with required answers missing, completes them, submits and shares; a second browser context
of the same contact edits another section meanwhile; staff see the team layout with View as team."""

import re

import pytest
from django.conf import settings
from django.test import Client
from django.urls import reverse
from playwright.sync_api import expect

from core.tests.factories import TeamFactory, TournamentFactory, make_rescue_league
from documents.models import Document, Submission
from documents.tests.factories import DocumentFactory, team_contact
from tests.helpers import make_caller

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
]


def sign_in(browser, live_server, user):
    context = browser.new_context(base_url=live_server.url, viewport={"width": 1280, "height": 900})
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


def test_contact_fills_uploads_submits_and_shares(browser, live_server, portal, tmp_path):
    tournament, team, document, contact = portal
    url = document_url(tournament, team, document)
    first = sign_in(browser, live_server, contact)
    second = sign_in(browser, live_server, contact)
    page1, page2 = first.new_page(), second.new_page()
    errors = []
    for p in (page1, page2):
        p.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        p.on("pageerror", lambda e: errors.append(f"uncaught: {e}"))

    page1.goto(url)
    page2.goto(url)
    expect(page1.get_by_role("heading", name="Wolves")).to_be_visible()

    # Section 1: the category, saved by itself.
    page1.get_by_role("button", name="Senior").click()
    expect(page1.locator("[data-save-status]")).to_contain_text("Saved")
    # The second context edits another section at the same time.
    page2.get_by_label("Extra link").fill("https://example.org/extra")
    page2.get_by_label("Extra link").blur()
    expect(page2.locator("[data-save-status]")).to_contain_text("Saved")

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
    page1.locator('[data-act="upload"]').click()
    expect(page1.get_by_role("link", name="team.pdf")).to_be_visible()

    # Both contexts' answers are in the draft; nothing was dropped by the other save.
    submission = Submission.objects.get(document=document, team=team)
    assert submission.answers["q_kind"] == ["senior"]
    assert submission.answers["q_extra"] == "https://example.org/extra"
    assert submission.answers["q_video"] == "https://youtu.be/abc"
    assert submission.submitted_at is None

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
    page2.reload()
    page2.get_by_label("Extra link").fill("https://example.org/other")
    page2.get_by_label("Extra link").blur()
    expect(page2.locator("[data-save-status]")).to_contain_text("Saved")
    submission.refresh_from_db()
    assert submission.versions.count() == 1
    assert errors == [], f"browser console errors: {errors}"
    first.close()
    second.close()


def test_two_files_are_uploaded_and_one_removed_and_a_written_answer_has_an_image_button(
    browser, live_server, portal, tmp_path
):
    tournament, team, document, contact = portal
    document.blocks = [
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
        }
    ]
    document.save()
    context = sign_in(browser, live_server, contact)
    page = context.new_page()
    page.goto(document_url(tournament, team, document))
    expect(page.get_by_role("button", name="Insert image")).to_be_visible()

    for name in ("one.pdf", "two.pdf"):
        path = tmp_path / name
        path.write_bytes(PDF)
        page.locator("#q-q_files").set_input_files(str(path))
        page.locator('[data-act="upload"]').click()
        expect(page.get_by_role("link", name=name)).to_be_visible()
    # The question is full: no picker; one file removed brings it back, the other stays.
    expect(page.locator("[data-file-picker]")).to_be_hidden()
    outline = page.locator('[data-outline-item="b_files"]')
    expect(outline).to_have_class(re.compile("is-complete"))
    page.get_by_role("button", name="Remove one.pdf").click()
    expect(page.get_by_role("link", name="one.pdf")).to_have_count(0)
    expect(page.get_by_role("link", name="two.pdf")).to_be_visible()
    expect(page.locator("[data-file-picker]")).to_be_visible()
    assert [f.original_name for f in Submission.objects.get(team=team).files.all()] == ["two.pdf"]
    context.close()


def test_staff_view_as_team_sees_the_team_layout(browser, live_server, portal):
    tournament, team, document, _contact = portal
    host = make_caller("host", tournament)
    context = sign_in(browser, live_server, host)
    staff = context.new_page()
    staff.goto(f"/t/{tournament.slug}/team/{team.pk}/documents/{document.pk}/")
    expect(staff.get_by_text("You are viewing as Wolves")).to_be_visible()
    expect(staff.get_by_role("navigation", name="Team portal")).to_be_visible()
    expect(staff.get_by_role("heading", name="Wolves")).to_be_visible()
    # The staff sidebar is not part of the team layout.
    assert (
        staff.locator(".sidebar").count() == 0 or not staff.locator(".sidebar").first.is_visible()
    )
    # The organiser's Answers tab loads too.
    staff.goto(f"/t/{tournament.slug}/documents/answers/")
    expect(
        staff.get_by_text("Wolves").first.or_(staff.get_by_text("Answers").first)
    ).to_be_visible()
    context.close()
    assert Document.objects.filter(pk=document.pk).exists()
