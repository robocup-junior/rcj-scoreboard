"""Activity names artwork files (#748); their long names must not push the record buttons away."""

from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from PIL import Image
from playwright.sync_api import expect


def _png(colour):
    data = BytesIO()
    Image.new("RGB", (60, 40), colour).save(data, "PNG")
    return SimpleUploadedFile("art.png", data.getvalue(), "image/png")


def test_an_open_record_beside_artwork_file_names_fits_the_table(
    host_page, smoke, settings, tmp_path
):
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
    page = host_page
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
