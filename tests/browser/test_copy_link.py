from django.conf import settings
from django.test import Client
from django.urls import reverse
from playwright.sync_api import expect

from core.models import JoinLink
from core.tests.factories import ShortLinkFactory, UserFactory


def _open_short_links(page, context, live_server):
    link = ShortLinkFactory(code="rules")
    client = Client()
    client.force_login(UserFactory(is_superuser=True, is_staff=True))
    cookie = client.cookies[settings.SESSION_COOKIE_NAME]
    context.add_cookies([{"name": cookie.key, "value": cookie.value, "url": live_server.url}])
    page.goto(reverse("core:shortlink_list"))
    return page.get_by_role("row", name=link.name, exact=False).locator("button[data-copy-text]")


def test_repeated_copy_restores_the_original_label(page, context, live_server):
    page.add_init_script(
        """
        Object.defineProperty(navigator, "clipboard", {
          value: {writeText: async (text) => { window.copiedText = text; }},
        });
        """
    )
    page.clock.install()
    button = _open_short_links(page, context, live_server)

    button.click()
    expect(button).to_have_text("Copied")
    button.click()
    assert page.evaluate("window.copiedText") == f"{live_server.url}/s/rules/"

    page.clock.fast_forward(2500)
    expect(button).to_have_text("Copy", timeout=1000)


def test_failed_short_link_copy_reports_the_failure(page, context, live_server):
    page.add_init_script(
        """
        Object.defineProperty(navigator, "clipboard", {
          value: {writeText: async () => { throw new DOMException("Denied", "NotAllowedError"); }},
        });
        """
    )
    button = _open_short_links(page, context, live_server)
    button.click()

    expect(button).to_have_text("Couldn't copy", timeout=1000)


def test_failed_join_link_copy_selects_the_url(host_page, smoke):
    link = JoinLink.create_for(smoke.tournament, label="Help out")
    page = host_page
    page.add_init_script(
        """
        Object.defineProperty(navigator, "clipboard", {
          value: {writeText: async () => { throw new DOMException("Denied", "NotAllowedError"); }},
        });
        """
    )
    page.goto(
        reverse("tournament:join_link_edit", kwargs={"slug": smoke.tournament.slug, "pk": link.pk})
    )
    button = page.locator(f'[data-copy-target="join-url-{link.pk}"]')
    field = page.get_by_role("textbox", name="Help out")

    expect(button).to_be_visible()
    button.click()

    expect(field).to_be_focused()
    assert field.evaluate("field => [field.selectionStart, field.selectionEnd]") == [
        0,
        len(field.input_value()),
    ]
