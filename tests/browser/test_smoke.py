"""Browser smoke tests: the sign-in form and the one JS-heavy flow a unit test cannot see. The
stage fixtures page-renders stage was dropped (round 2: no page-renders tests)."""

import re

from django.core import mail
from playwright.sync_api import expect

from tests.browser.conftest import assert_no_console_errors


def test_magic_link_login_then_enter_results(page, live_server, smoke):
    page.goto("/accounts/login/")
    page.get_by_label("Email").fill(smoke.host.email)
    page.get_by_role("button", name="Send me a sign-in link").click()
    page.wait_for_url("**/accounts/login/sent/")

    # Under pytest the email backend is locmem, so the link is in the outbox.
    (message,) = mail.outbox
    link = re.search(r"https?://\S+/accounts/login/verify/\?\S+", message.body).group(0)
    page.goto(link)

    page.goto(f"/t/{smoke.tournament.slug}/leagues/SMK/")
    expect(page.get_by_role("heading", name=re.compile("Smoke League"))).to_be_visible()

    # enter_results.js: a saved row is marked scored and the counter drops live.
    page.goto(f"/t/{smoke.tournament.slug}/matches/enter/")
    rows = page.locator("form.mre-row")
    expect(rows).to_have_count(3)
    remaining = page.locator("#mre-remaining")
    expect(remaining).to_have_text("3 of 3 left to score")

    first = smoke.matches[0]
    row = rows.first  # ordered by start time, so this is matches[0]
    expect(row).to_contain_text(first.home_team.name)
    row.locator('input[name="home_goals"]').fill("2")
    row.locator('input[name="away_goals"]').fill("1")
    row.get_by_role("button", name="Save").click()

    # The saved row is marked scored and the counter drops live, with no reload; the total
    # stays. What the page does with a scored row afterwards (keep, hide, expire) is left
    # unasserted on purpose.
    expect(row).to_have_class(re.compile(r"\bis-scored\b"))
    expect(remaining).to_have_text("2 of 3 left to score")
    expect(remaining).to_have_attribute("data-total", "3")
    expect(page.locator(".mre-error")).to_have_count(0)
    first.refresh_from_db()
    assert (first.status, first.home_goals, first.away_goals) == ("completed", 2, 1)
    assert_no_console_errors(page)
