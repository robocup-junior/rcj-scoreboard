"""The team portal in a German browser: the texts its scripts write are German too."""

import re

import pytest
from playwright.sync_api import expect

from tests.browser.conftest import sign_in
from tests.browser.test_portal_flow import document_url, portal  # noqa: F401 (fixture)

pytestmark = [pytest.mark.browser, pytest.mark.django_db(transaction=True)]


def test_a_contact_works_in_german(browser, live_server, portal, tmp_path):  # noqa: F811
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
    page.screenshot(path="test-results/browser/x-team-document.png")
    page.get_by_role("button", name=re.compile("Abgeben")).click()
    expect(page.get_by_role("alertdialog")).to_contain_text(
        "Pflichtfragen haben noch keine Antwort"
    )
    page.screenshot(path="test-results/browser/x-team-submit.png")
    base = page.url.split("/document")[0]
    for name in ("", "/documents/", "/files/"):
        page.goto(base.rstrip("/") + (name or "/"))
        expect(page.locator("html")).to_have_attribute("lang", "de")
        page.screenshot(path=f"test-results/browser/x-team-{name.strip('/') or 'home'}.png")
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(base.rstrip("/") + "/")
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    page.screenshot(path="test-results/browser/x-team-phone.png")
    assert errors == []
    context.close()
