"""Browser flow of the documents app: add a document from a template, hand it in as the team via
View as team, then see it on the status page and the Open view."""

import json
import re

from playwright.sync_api import expect

from core.tests.factories import TeamFactory
from documents.library import import_bundled
from documents.models import Document, DocumentType, Submission
from documents.tests.factories import add_document, document_of, seed_standard, tournament_type
from documents.types import copy_to_tournament, type_differences
from tests.browser.conftest import assert_no_console_errors
from tests.browser.picklist import pick


def test_add_from_template_hand_in_as_team_and_review_page(host_page, smoke):
    page, slug = host_page, smoke.tournament.slug
    team = TeamFactory(league=smoke.league, name="Wolves")
    template = tournament_type(smoke.tournament, "video")

    # 1. The host adds a document from the template on the Documents hub and saves its editor.
    page.goto(f"/t/{slug}/documents/")
    form = page.get_by_role("form", name="Add a document to SMK")
    pick(form, f"From template: {template.name}")
    form.get_by_role("button", name="Add document", exact=True).click()
    page.wait_for_url(re.compile(r"/leagues/SMK/documents/add/"))
    assert not Document.objects.filter(league=smoke.league).exists()  # unsaved until Save
    page.get_by_role("button", name="Save", exact=True).click()
    page.wait_for_url(re.compile(r"/documents/(\?.*)?#league-"))
    document = document_of(smoke.league, "video")

    # 2. The host opens the team's portal through View as team and hands the document in.
    page.goto(f"/t/{slug}/teams/")
    row = page.locator("tr", has_text="Wolves")
    href = row.get_by_role("link", name=re.compile("View as team")).get_attribute("href")
    assert f"/team/{team.pk}/" in href
    page.goto(f"/t/{slug}/team/{team.pk}/documents/{document.pk}/")
    expect(page.get_by_text("You are viewing as Wolves")).to_be_visible()
    # The answer and the Submit go through the JSON endpoints on purpose; the page's own form
    # is covered by test_portal_flow.py.
    token = next(c["value"] for c in page.context.cookies() if c["name"] == "csrftoken")
    headers = {"X-CSRFToken": token, "Content-Type": "application/json"}
    base = f"/t/{slug}/team/{team.pk}/documents/{document.pk}/"
    body = json.dumps({"question_id": "link", "value": "https://youtu.be/abc"})
    assert page.request.post(base + "answer/", data=body, headers=headers).ok
    assert page.request.post(base + "submit/", data="{}", headers=headers).ok
    submission = Submission.objects.get(document=document, team=team)
    assert submission.answers == {"link": "https://youtu.be/abc"}
    assert submission.versions.count() == 1

    # 3. The status page lists the hand-in, the organizer's Open view opens for the team (the
    # review page itself is for assigned reviewers only).
    page.goto(f"/t/{slug}/documents/status/")
    expect(page.get_by_text("Wolves").first).to_be_visible()
    page.goto(f"/t/{slug}/leagues/SMK/documents/{document.pk}/team/{team.pk}/")
    expect(page.get_by_text("Wolves").first).to_be_visible()
    assert_no_console_errors(page)


def test_the_block_builder_keeps_its_layout_and_a_plain_save_leaves_the_document_equal_to_its_template(
    host_page, smoke
):
    """The type button never covers the title field at a narrow width (a view test cannot see
    layout), and saving the editor without touching a block writes the blocks the shipped file
    upload template has, so the document does not turn into a changed one (the builder adds keys
    of its own, and a saved ``max_files`` of 1 once did)."""
    import_bundled()
    site = DocumentType.objects.get(tournament__isnull=True, name="Bill of materials (PDF upload)")
    copy = copy_to_tournament([site], smoke.tournament)[0]
    document = add_document(smoke.league, copy)
    assert type_differences(document) == []

    page = host_page
    page.set_viewport_size({"width": 1024, "height": 800})
    page.goto(f"/t/{smoke.tournament.slug}/leagues/SMK/documents/{document.pk}/?tab=blocks")
    type_button = page.locator("[data-question-type] button").first.bounding_box()
    title = page.locator("[data-question-title]").first.bounding_box()
    apart = (
        type_button["x"] + type_button["width"] <= title["x"]
        or title["x"] + title["width"] <= type_button["x"]
        or type_button["y"] + type_button["height"] <= title["y"]
        or title["y"] + title["height"] <= type_button["y"]
    )
    assert apart, (type_button, title)

    page.get_by_role("button", name="Save", exact=True).click()
    page.wait_for_url(re.compile(rf"/t/{smoke.tournament.slug}/documents/(\?.*)?(#.*)?$"))
    document.refresh_from_db()
    assert type_differences(document) == []
    assert_no_console_errors(page)


def test_the_deadline_bar_counts_the_ticks_and_the_shortcut_fills_it(host_page, smoke):
    page = host_page
    seed_standard(smoke.league)
    page.goto(f"/t/{smoke.tournament.slug}/documents/")
    apply = page.get_by_role("button", name=re.compile("Set on the ticked rows"))
    expect(apply).to_be_disabled()
    page.get_by_label("Tick every document of SMK").check()
    expect(apply).to_have_text("Set on the ticked rows (3)")
    page.get_by_role("button", name="Two weeks before").click()
    expect(page.locator("#bar-time")).to_have_value("23:59")
    apply.click()
    page.wait_for_url("**/documents/")
    assert Document.objects.filter(league=smoke.league, default_deadline__isnull=False).count() == 3
    expect(page.get_by_text(re.compile("AoE")).first).to_be_visible()
    assert_no_console_errors(page)


def test_date_picker_keeps_keyboard_focus_after_a_press(host_page, smoke):
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/edit/")
    grid = page.locator(".date-range-grid")
    first = grid.locator("button[data-key]").nth(3)
    key = first.get_attribute("data-key")
    first.focus()
    page.keyboard.press("Enter")
    expect(page.locator(f'.date-range-grid button[data-key="{key}"]')).to_be_focused()
    # A second press on a later day works without tabbing back into the grid.
    page.keyboard.press("Tab")
    page.keyboard.press("Enter")
    assert page.locator(".date-range-grid button.e").count() == 1
