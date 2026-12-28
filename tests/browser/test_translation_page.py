"""The page translators get from scripts/translation_page: what their download holds."""

import json

import pytest
from django.conf import settings
from playwright.sync_api import expect

from core.i18n import catalogs


def _text(english, german, formal="Formell"):
    return {
        "domain": "django",
        "context": None,
        "english": [english],
        "note": "",
        "at": ["templates/home.html"],
        "places": [],
        "hidden": None,
        "translations": {
            "de": {"forms": [german], "state": "agent"},
            "de-formal": {"forms": [formal], "state": "agent" if formal else "same"},
        },
    }


@pytest.fixture
def review_page(browser, tmp_path):
    data = {
        "languages": {
            "de": {"name": "Deutsch", "forms": ["1", "0, 2, 3, 4, …"]},
            "de-formal": {"name": "Formal", "forms": ["1", "0, 2, 3, 4, …"], "parent": "Deutsch"},
        },
        "pictures": [],
        "texts": [_text("Home", "Startseite", formal=""), _text("Send", "Senden")],
        "placeholder": catalogs._PLACEHOLDER.pattern,
        "tag": catalogs._TAG.pattern,
    }
    template = settings.BASE_DIR / "scripts/translation_page/page.html"
    file = tmp_path / "translations.html"
    html = template.read_text("utf-8").replace("/*DATA*/null", json.dumps(data))
    file.write_text(html, encoding="utf-8")
    context = browser.new_context()
    page = context.new_page()
    page.goto(file.as_uri())
    yield page
    context.close()


def test_a_changed_text_counts_only_once_it_is_confirmed(review_page):
    home, send = review_page.locator(".row").all()
    notice = review_page.locator("#open")
    home.get_by_role("button", name="Looks right").click()
    expect(notice).to_be_hidden()

    send.locator("textarea").first.fill("Abschicken")
    expect(send.locator(".state").first).to_have_text("not confirmed yet")
    expect(notice).to_contain_text("1 text you changed is not in the download yet")
    review_page.locator("#filter").select_option("open")
    expect(review_page.locator(".row")).to_have_count(1)

    review_page.get_by_role("button", name="Use my text").click()
    expect(notice).to_be_hidden()
    with review_page.expect_download() as download:
        review_page.locator("#download").click()
    texts = json.loads(download.value.path().read_text("utf-8"))["de"]
    assert [text["forms"] for text in texts] == [["Startseite"], ["Abschicken"]]

    # A formal text that starts as a copy counts too, before anyone types.
    review_page.locator("#filter").select_option("all")
    review_page.get_by_role("button", name="Write a different text").click()
    expect(notice).to_contain_text("1 text you changed is not in the download yet")
