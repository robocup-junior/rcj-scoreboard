"""Add tournament: a fresh form starts on the browser's zone, not the server default."""

from django.conf import settings
from django.test import Client

from tests.helpers import make_caller


def test_fresh_create_form_picks_the_browser_zone(browser, live_server, smoke):
    admin = make_caller("region_admin", smoke.tournament)
    client = Client()
    client.force_login(admin)
    cookie = client.cookies[settings.SESSION_COOKIE_NAME].value
    zone = "Pacific/Auckland"
    assert zone != settings.TIME_ZONE
    context = browser.new_context(base_url=live_server.url, timezone_id=zone)
    context.add_cookies(
        [{"name": settings.SESSION_COOKIE_NAME, "value": cookie, "url": live_server.url}]
    )
    try:
        page = context.new_page()
        page.goto("/tournaments/new/")
        checked = page.locator('input[type=radio][name="timezone"]:checked')
        assert checked.count() == 1
        assert checked.get_attribute("value") == zone
    finally:
        context.close()
