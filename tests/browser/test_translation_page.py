"""The page translators get from scripts/translation_page: what their download holds."""

import json

import pytest
from django.conf import settings
from playwright.sync_api import expect

from core.i18n import catalogs


def _text(english, german, group, context=None, domains=("django",)):
    return {
        "domains": list(domains),
        "group": group,
        "context": context,
        "english": [english],
        "note": "",
        "at": ["templates/home.html"],
        "places": [],
        "hidden": None,
        "translations": {"de": {"forms": [german], "state": "agent"}},
    }


@pytest.fixture
def review_page(browser, tmp_path):
    data = {
        "languages": {"de": {"name": "Deutsch", "forms": ["1", "0, 2, 3, 4, …"]}},
        "pictures": [],
        "texts": [
            _text("Home", "Startseite", 0),
            _text("Send", "Senden", 1),
            _text("Open", "Offen", 2, context="question"),
            _text("Open", "Öffnen", 2, context="button", domains=("django", "djangojs")),
        ],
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
    home, send = review_page.locator(".row").all()[:2]
    notice = review_page.locator("#open")
    home.get_by_role("button", name="Looks right").click()
    expect(notice).to_be_hidden()

    send.locator("textarea").fill("Abschicken")
    expect(send.locator(".state")).to_have_text("not confirmed yet")
    expect(notice).to_contain_text("1 text you changed is not in the download yet")
    review_page.locator("#filter").select_option("open")
    expect(review_page.locator(".row")).to_have_count(1)

    review_page.get_by_role("button", name="Use my text").click()
    expect(notice).to_be_hidden()
    with review_page.expect_download() as download:
        review_page.locator("#download").click()
    texts = json.loads(download.value.path().read_text("utf-8"))["de"]
    assert [text["forms"] for text in texts] == [["Startseite"], ["Abschicken"]]


def test_the_same_english_stands_together_and_takes_one_click(review_page):
    group = review_page.locator(".group")
    expect(group.locator(".group-head")).to_contain_text("2 texts with the same English")
    state, button = group.locator(".row").all()
    button.get_by_role("button", name="Use this for all 2").click()
    expect(state.locator("textarea")).to_have_value("Öffnen")
    expect(group.locator(".state")).to_have_text(["reviewed", "reviewed"])

    # The work is kept in the browser.
    review_page.reload()
    expect(group.locator("textarea").first).to_have_value("Öffnen")
    expect(group.locator(".state")).to_have_text(["reviewed", "reviewed"])
    with review_page.expect_download() as download:
        review_page.locator("#download").click()
    texts = json.loads(download.value.path().read_text("utf-8"))["de"]
    assert [(text["domain"], text["context"], text["forms"]) for text in texts] == [
        ("django", "question", ["Öffnen"]),
        ("django", "button", ["Öffnen"]),
        ("djangojs", "button", ["Öffnen"]),
    ]
