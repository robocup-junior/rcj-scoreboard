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


def _no_two_overlap(boxes):
    for i, (name_a, a) in enumerate(boxes):
        for name_b, b in boxes[i + 1 :]:
            apart = (
                a["x"] + a["width"] <= b["x"] + 0.5
                or b["x"] + b["width"] <= a["x"] + 0.5
                or a["y"] + a["height"] <= b["y"] + 0.5
                or b["y"] + b["height"] <= a["y"] + 0.5
            )
            assert apart, (name_a, a, name_b, b)


def test_block_builder_row_never_overlaps_and_a_plain_save_keeps_a_document_equal_to_its_template(
    host_page, smoke
):
    """Question row: type button, title field, Required checkbox and label, and the move and
    remove buttons are pairwise apart at every width (a view test cannot see layout).

    Plain save: saving the editor without touching a block must not turn the document into a
    changed one: the builder adds no key the template lacks (a saved ``max_files`` of 1 and a
    default block ``weight`` once did), and a template that states the default weight still
    matches."""
    from core.tests.factories import LeagueFactory

    import_bundled()
    sites = {
        name: DocumentType.objects.get(tournament__isnull=True, name=name)
        for name in ("Bill of materials (PDF upload)", "Team description paper")
    }
    bom, paper = copy_to_tournament(list(sites.values()), smoke.tournament)
    page, slug = host_page, smoke.tournament.slug

    def plain_save(document, what):
        assert type_differences(document) == [], what
        page.goto(f"/t/{slug}/leagues/{document.league.abbrev}/documents/{document.pk}/?tab=blocks")
        page.get_by_role("button", name="Save", exact=True).click()
        page.wait_for_url(re.compile(rf"/t/{slug}/documents/(\?.*)?(#.*)?$"))
        document.refresh_from_db()
        assert type_differences(document) == [], what

    # Question row at three widths, on one page load.
    document = add_document(smoke.league, bom)
    page.goto(f"/t/{slug}/leagues/SMK/documents/{document.pk}/?tab=blocks")
    card = page.locator(".document-question-card").first
    parts = {
        "type": card.locator("[data-question-type] button").first,
        "title": card.locator("[data-question-title]"),
        "required box": card.locator("[data-question-required]"),
        "required label": card.locator("[data-question-required-wrap] label"),
        "up": card.locator("[data-move-question='-1']"),
        "down": card.locator("[data-move-question='1']"),
        "remove": card.locator("[data-remove-question]"),
    }
    for width in (1024, 768, 375):
        page.set_viewport_size({"width": width, "height": 800})
        try:
            _no_two_overlap([(name, part.bounding_box()) for name, part in parts.items()])
        except AssertionError as error:
            raise AssertionError(f"width {width}: {error}") from error
    page.set_viewport_size({"width": 1280, "height": 800})

    # Plain save: the shipped Bill of materials, the Team description paper, and a Bill of
    # materials whose template states the default block weight.
    plain_save(document, "bill of materials")
    plain_save(add_document(smoke.league, paper), "team description paper")
    for block in bom.blocks:
        block["weight"] = 1
    bom.save()
    other = LeagueFactory(tournament=smoke.tournament, abbrev="OTH")
    plain_save(add_document(other, bom), "explicit weight")
    assert_no_console_errors(page)


def test_the_deadline_bar_counts_the_ticks_and_the_date_picker_keeps_keyboard_focus(
    host_page, smoke
):
    page = host_page
    seed_standard(smoke.league)
    page.goto(f"/t/{smoke.tournament.slug}/documents/")
    apply = page.get_by_role("button", name=re.compile("Set deadline"))
    expect(apply).to_be_disabled()
    defaults = page.get_by_label("Use the deadline above for new documents in SMK")
    defaults.check()
    expect(apply).to_have_text("Set deadline (1)")
    expect(apply).to_be_enabled()
    defaults.uncheck()
    page.get_by_label("Tick every document of SMK").check()
    expect(apply).to_have_text("Set deadline (3)")
    page.get_by_role("button", name="Three weeks before").click()
    expect(page.locator("#bar-time")).to_have_value("23:59")
    apply.click()
    page.wait_for_url("**/documents/")
    assert Document.objects.filter(league=smoke.league, default_deadline__isnull=False).count() == 3
    expect(page.get_by_text(re.compile("AoE")).first).to_be_visible()

    # The date picker keeps keyboard focus after a press (another page, same session).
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
    assert_no_console_errors(page)
