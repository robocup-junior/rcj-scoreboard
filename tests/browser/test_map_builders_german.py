"""The public map builders in German, on a wide and a narrow screen."""

import json

import pytest
from django.urls import reverse

pytestmark = [pytest.mark.browser, pytest.mark.django_db(transaction=True)]


@pytest.mark.parametrize("width", [1280, 390])
@pytest.mark.parametrize("kind", ["line", "maze"])
def test_a_visitor_draws_a_map_in_german(browser, live_server, kind, width):
    context = browser.new_context(
        locale="de-DE", viewport={"width": width, "height": 900}, accept_downloads=True
    )
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(live_server.url + reverse("rescue_public:home"))
    page.get_by_role("heading", name="Karten-Editoren").first.wait_for()
    page.screenshot(path=f"test-results/browser/german-builders-{width}.png", full_page=True)
    page.goto(live_server.url + reverse(f"rescue_public:{kind}"))
    page.get_by_text("Klicke auf eine Kachel oder ein Element").first.wait_for()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(path=f"test-results/browser/german-{kind}-{width}.png", full_page=True)
    page.get_by_role("button", name="+ Etage").click()
    page.get_by_role("button", name="Etage 1 entfernen").wait_for()
    with page.expect_download() as download:
        page.get_by_text("JSON exportieren").first.click()
    document = json.loads(download.value.path().read_text("utf-8"))
    assert document["size"]["floors"] == 2
    assert not errors
    context.close()
