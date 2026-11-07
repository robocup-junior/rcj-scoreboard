"""Browser smoke tests: the pages and the one JS-heavy flow a unit test cannot see."""

import re

from django.core import mail
from playwright.sync_api import expect

from tests.browser.conftest import assert_no_console_errors


def test_magic_link_login(page, live_server, smoke):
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
    assert_no_console_errors(page)


def test_league_page_and_progress(host_page, smoke):
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/leagues/SMK/")
    expect(page.get_by_role("heading", name=re.compile("Smoke League"))).to_be_visible()

    page.get_by_role("link", name="Progress").first.click()
    page.wait_for_url(f"**/stages/{smoke.stage.pk}/progress/")
    expect(page.get_by_text("0 of 3 matches reported")).to_be_visible()
    assert_no_console_errors(page)


def test_enter_results_save(host_page, smoke):
    page = host_page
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


def test_stage_schedule_renders(host_page, smoke):
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/leagues/SMK/stages/{smoke.stage.pk}/schedule/")
    expect(page.get_by_role("heading", level=1)).to_be_visible()
    expect(page.locator("body")).to_contain_text(smoke.matches[0].code)
    assert_no_console_errors(page)
