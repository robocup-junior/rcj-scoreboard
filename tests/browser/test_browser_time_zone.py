"""New-tournament forms start on the browser's time zone; a re-render keeps the user's pick."""

from django.conf import settings
from django.test import Client
from playwright.sync_api import expect

URL = "/tournaments/new/"


def _page(browser, live_server, user, zone):
    context = browser.new_context(base_url=live_server.url, timezone_id=zone)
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
    return context, context.new_page()


def _zone(page):
    return page.locator("[data-pl-popover]").filter(has=page.locator('input[name="timezone"]'))


def test_fresh_form_preselects_the_browser_zone(browser, live_server, admin_user):
    context, page = _page(browser, live_server, admin_user, "America/New_York")
    try:
        page.goto(URL)
        expect(_zone(page).locator("[data-pl-pop-btn]")).to_have_text("America/New_York")
    finally:
        context.close()


def test_re_render_keeps_the_posted_zone(browser, live_server, admin_user):
    context, page = _page(browser, live_server, admin_user, "Europe/Vienna")
    try:
        page.goto(URL)
        zone = _zone(page)
        zone.locator("[data-pl-pop-btn]").click()
        zone.get_by_role("searchbox").fill("Tokyo")
        zone.get_by_text("Asia/Tokyo", exact=True).click()
        page.locator(
            "main form button.btn-primary, .page form button.btn-primary"
        ).click()  # empty name: the form re-renders
        page.wait_for_load_state()
        expect(_zone(page).locator("[data-pl-pop-btn]")).to_have_text("Asia/Tokyo")
    finally:
        context.close()
