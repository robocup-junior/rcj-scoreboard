"""Browser check for W3-E3: the contact kinds page, and a new kind as a sub-tick in the audience
tree of the compose page; then the badge preview (the picks and the size go to the PDF) and the
activity table beside long artwork file names."""

import re
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from PIL import Image
from playwright.sync_api import expect

from core.models import ContactKind
from core.tests.factories import TeamFactory
from tests.browser.conftest import open_picklist
from tests.browser.picklist import pick


def _png(colour):
    data = BytesIO()
    Image.new("RGB", (60, 40), colour).save(data, "PNG")
    return SimpleUploadedFile("art.png", data.getvalue(), "image/png")


def test_a_kind_is_added_shows_in_the_tree_is_deleted_in_red_the_roles_list_fits_and_badges_post(
    host_page, smoke, settings, tmp_path
):
    page = host_page
    team = TeamFactory(league=smoke.league, name="Wolves")
    # Add a kind: it appears as a sub-tick in the audience tree of the compose page.
    page.goto(f"/t/{smoke.tournament.slug}/contact-kinds/")
    expect(page.get_by_label("Name of Member")).to_be_visible()
    page.get_by_label("New contact kind").fill("Coach")
    page.get_by_role("button", name="Save").click()
    expect(page.get_by_label("Name of Coach")).to_be_visible()
    assert ContactKind.objects.filter(tournament=smoke.tournament, key="coach").exists()
    page.goto(f"/t/{smoke.tournament.slug}/mail/")
    hidden = page.locator('input[data-aud-contact][data-kind="coach"]')
    assert hidden.count() >= 1
    assert hidden.first.get_attribute("data-label") == "Coach"

    # Deleting a kind in use is a red confirmation that moves the contacts.
    team.contacts.create(email="c@example.test", kind="coach")
    page.goto(f"/t/{smoke.tournament.slug}/contact-kinds/")
    page.get_by_role("link", name="Delete").click()
    expect(page.get_by_text("1 contact")).to_be_visible()
    pick(page.locator("#move_to"), "Mentor")
    page.get_by_role("button", name="Move and delete").click()
    page.wait_for_url(re.compile(r"/contact-kinds/$"))
    assert team.contacts.get().kind == "mentor"
    assert not ContactKind.objects.filter(tournament=smoke.tournament, key="coach").exists()

    # The role list on the team page shows Member and Mentor.
    page.goto(f"/t/{smoke.tournament.slug}/leagues/{smoke.league.abbrev}/teams/{team.pk}/edit/")
    field = page.locator("#id_contacts-0-kind").locator("xpath=ancestor::*[@data-pl-popover][1]")
    field.locator("[data-pl-pop-btn]").click()
    rows = field.locator("[data-pl-row] label")
    expect(rows).to_have_text(["Member", "Mentor"])
    # The form's CSS must not style the rows as text boxes, nor let the panel run out of the card.
    assert field.locator("[data-pl-row] input").first.bounding_box()["width"] < 30
    card = field.locator("xpath=ancestor::*[contains(@class,'team-contact-row')][1]").bounding_box()
    box = field.locator("[data-pl-pop-panel]").bounding_box()
    assert box["x"] + box["width"] <= card["x"] + card["width"]

    # The badge preview posts the picked badges to the server; the PDF it returns is the preview.
    comets = TeamFactory(league=smoke.league, name="Comets")
    for name in ("Eva", "Jo"):
        comets.contacts.create(name=name, email=f"{name}@example.test")
    page.goto(f"/t/{smoke.tournament.slug}/teams/?q=Comets")
    page.get_by_role("link", name="Print badges").click()
    count = page.locator("#badge-count")
    expect(count).to_have_text("2 of 2 selected")

    picker = open_picklist(page, "#badge-picker")
    picker.get_by_role("button", name="Clear").click()
    open_pdf = page.get_by_role("button", name="Open PDF")
    expect(open_pdf).to_be_disabled()
    expect(count).to_have_text("Select at least one badge.")
    picker.get_by_role("checkbox", name="Jo", exact=False).check()
    page.keyboard.press("Escape")
    expect(open_pdf).to_be_enabled()
    expect(count).to_have_text("1 of 2 selected")

    with page.expect_response(lambda r: r.url.endswith("/badges.pdf?q=Comets&badges=1")) as sent:
        page.get_by_label("Width (mm)", exact=True).fill("101.6")
    request = sent.value.request
    assert sent.value.headers["content-type"] == "application/pdf"
    assert "badge_width=101.6" in request.post_data
    jo = comets.contacts.get(name="Jo")
    assert f"picks=c{jo.pk}&" in request.post_data

    # Activity names artwork files (#748); their long names must not push the record buttons away.
    settings.MEDIA_ROOT = tmp_path
    slug = smoke.tournament.slug
    client = Client()
    client.force_login(smoke.host)
    client.post(
        reverse("tournament:badge_kind_create", kwargs={"slug": slug}),
        {"name": "Press", "artwork_file": _png("red")},
    )
    kind = smoke.tournament.badge_kinds.get(name="Press")
    client.post(
        reverse("tournament:badge_kind_edit", kwargs={"slug": slug, "pk": kind.pk}),
        {"name": "Press", "artwork_file": _png("blue")},
    )
    page.goto(f"/t/{slug}/activity/")
    row = page.locator("tbody tr", has_text="Badge kind Press").filter(has_text="updated")
    for side in ("Before", "After"):
        row.locator("summary", has_text=side).click()
        expect(row.locator("details[open] .record-fields")).to_be_visible()
        wrap = page.locator(".table-wrap")
        assert wrap.evaluate("w => w.scrollWidth <= w.clientWidth"), (
            f"{side} open: the table scrolls"
        )
        after = row.locator("summary", has_text="After").bounding_box()
        box = wrap.bounding_box()
        assert after["x"] + after["width"] <= box["x"] + box["width"]
        row.locator("summary", has_text=side).click()
