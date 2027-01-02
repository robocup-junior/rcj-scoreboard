"""An open dashboard shows by itself that a live score dropped out."""

import datetime as dt

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from soccer.tests.factories import MatchFactory
from soccer.tests.live_page import live
from tests.browser.conftest import assert_no_console_errors, sign_in

pytestmark = [pytest.mark.browser, pytest.mark.django_db(transaction=True)]


def _until(page, is_true):
    """Lets half a minute pass, and then waits for the real answer: moving the clock again would
    cut off a request that is on its way."""
    for _ in range(3):
        page.clock.run_for(31_000)
        for _ in range(25):
            page.wait_for_timeout(200)
            if is_true():
                return
    raise AssertionError("the page did not change")


@pytest.mark.console_errors_ok("the signed-out page is refused at the end, on purpose")
def test_a_drop_out_appears_and_goes_without_a_reload(
    page, context, live_server, public_tournament, stage, host
):
    """Slow: it loads the dashboard, and again for each change."""
    match = MatchFactory(stage=stage)
    live(match)
    sign_in(context, live_server, host)
    page.clock.install()
    page.goto(live_server.url + reverse("tournament:dashboard", args=[public_tournament.slug]))
    item = page.locator("#needs", has_text=f"No live score from match {match.code}")
    expect(item).to_have_count(0)

    # Somebody stands in the card with the keyboard: it changes only when they have left it.
    link = page.locator("#needs a").last
    link.focus()
    live(match, silent=dt.timedelta(seconds=90))
    dashboard = page.url
    with page.expect_response(lambda r: r.url == dashboard):  # it has the new to-dos
        page.clock.run_for(31_000)
    page.wait_for_timeout(300)
    expect(item).to_have_count(0)
    expect(link).to_be_focused()
    link.blur()
    _until(page, lambda: item.count() == 1)
    folded = page.locator("#todo-all")
    assert not folded.evaluate("(card) => card.open")

    live(match)
    _until(page, lambda: item.count() == 0)

    # The filter replaces the dashboard with its script; still only one of them asks.
    switch = page.get_by_label("Show tournament-wide to-dos")
    before = switch.element_handle()
    switch.click()
    page.clock.run_for(2_000)
    page.wait_for_function("(old) => !old.isConnected", arg=before)
    page.wait_for_timeout(500)  # the script starts again, and an open question is answered
    asked = []
    page.on("request", lambda r: "live-dropouts" in r.url and asked.append(r.url))
    _until(page, lambda: asked)
    assert len(asked) == 1
    assert_no_console_errors(page)

    # Signed out elsewhere: it is refused once and then stops asking.
    page.wait_for_timeout(500)  # the last answer is there, and the next question is planned
    context.clear_cookies()
    with page.expect_response(lambda r: "live-dropouts" in r.url) as refused:
        page.clock.run_for(31_000)
    assert refused.value.status == 401
    page.wait_for_timeout(500)
    asked.clear()
    page.clock.run_for(62_000)
    page.wait_for_timeout(500)
    assert asked == []


def test_the_list_of_all_to_dos_comes_when_nobody_is_busy_on_the_page(
    page, context, live_server, public_tournament, stage, host
):
    """Slow: it loads the dashboard four times."""
    match = MatchFactory(stage=stage)
    live(match)
    sign_in(context, live_server, host)
    page.clock.install()
    page.goto(live_server.url + reverse("tournament:dashboard", args=[public_tournament.slug]))
    # As it is while there is no to-do at all.
    page.locator("#todo-dashboard").evaluate("(list) => list.remove()")
    item = page.locator("#needs", has_text=f"No live score from match {match.code}")
    every = page.locator("#todo-all")

    page.get_by_role("link", name="Edit settings").first.focus()
    live(match, silent=dt.timedelta(seconds=90))
    _until(page, lambda: item.count() == 1)
    page.clock.run_for(31_000)
    expect(every).to_have_count(0)
    page.evaluate("document.activeElement.blur()")
    _until(page, lambda: every.count() == 1)
    expect(item).to_have_count(1)
    assert_no_console_errors(page)
