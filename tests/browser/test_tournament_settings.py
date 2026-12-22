"""Browser checks for tournament and ranking settings."""

import pytest
from playwright.sync_api import expect

from tests.browser.conftest import open_picklist
from tests.browser.picklist import pick


def _source(page):
    return open_picklist(page, 'input[name="people_source"]')


@pytest.mark.console_errors_ok("a failed save answers 400 by design")
def test_the_slot_manager_season_opens_keeps_its_value_and_a_wrong_one_comes_back_with_its_error(
    host_page, smoke
):
    host_page.goto(f"/t/{smoke.tournament.slug}/edit/")
    season = host_page.locator("#slot-manager-season-field")
    field = host_page.get_by_label("Slot manager season")
    expect(season).to_be_hidden()

    pick(_source(host_page), "Slot manager")
    expect(season).to_be_visible()
    slot_manager = host_page.locator('input[name="people_source"][value="slot_manager"]')
    expect(slot_manager).to_have_attribute("aria-controls", "slot-manager-season-field")
    field.fill("2027")

    pick(_source(host_page), "Entered here")
    expect(season).to_be_hidden()
    pick(_source(host_page), "Slot manager")
    expect(field).to_have_value("2027")

    # A wrong season comes back open with its error.
    field.fill("1999")
    host_page.get_by_role("button", name="Save").click()
    expect(host_page.get_by_role("alert").filter(has_text="Not saved")).to_be_visible()
    expect(host_page.locator("#slot-manager-season-field")).to_be_visible()
    expect(host_page.locator("#slot-manager-season-field .invalid-feedback")).to_be_visible()


@pytest.fixture
def runs_page(host_page, smoke):
    from django.urls import reverse

    from core.tests.factories import LeagueFactory
    from rescue.league_provisioning import provision_rescue_league
    from rescue.models import RescueRankingConfig

    league = LeagueFactory(tournament=smoke.tournament, league_type="rescue", abbrev="RL")
    provision_rescue_league(league, "line")
    config = RescueRankingConfig.objects.create(stage=league.stages.get(name="Main competition"))
    host_page.goto(reverse("rescue:ranking_runs", kwargs={"slug": smoke.tournament.slug}))
    return host_page, config


@pytest.mark.console_errors_ok("The first value is invalid; a stale save answers 409 by design")
def test_runs_keep_an_edit_typed_while_saving_and_a_late_conflict_keeps_the_draft(runs_page):
    page, config = runs_page
    best = page.get_by_label("Best N runs")

    def saving(response):
        return response.request.method == "POST" and response.url == page.url

    # Wait for the 500 ms autosave after releasing the first settings response.
    for first, final in (("4", 5), ("0", 6)):
        # Hold the first reply until the host has typed a second value.
        page.evaluate("""() => {
            const send = window.fetch;
            window.fetch = (url, options) => {
                const response = send(url, options);
                if (options?.method !== "POST") return response;
                window.fetch = send;
                return new Promise(resolve => { window.release = () => resolve(response); });
            };
        }""")
        best.fill(first)
        with page.expect_response(saving):
            best.blur()
        best.fill(str(final))
        best.blur()
        with page.expect_response(saving) as saved:
            page.evaluate("window.release()")
        assert saved.value.ok, f"first={first}"
        config.refresh_from_db()
        assert config.best_n == final

    # A second card gets a 409 while the first one's redraw is in flight (the redraw may fail).
    for redraw_fails, stale in ((False, 3), (True, 4)):
        page.reload()
        best = page.get_by_label("Best N runs")
        # Hold the GET until the other save has been refused. The POSTs go to the server.
        page.evaluate(
            """fail => {
            const send = window.fetch;
            window.fetch = (url, options) => {
                if (options?.headers?.["X-Requested-With"] !== "tab-swap") return send(url, options);
                window.fetch = send;
                return new Promise((resolve, reject) => {
                    window.finishRedraw = () => fail ? reject(new Error("offline")) : resolve(send(url, options));
                });
            };
        }""",
            redraw_fails,
        )
        publishing = page.locator('form[aria-label="Public view of RL"]')
        picklist = open_picklist(publishing, 'input[name$="-score_display"]')
        picklist.locator('input[type="radio"]:not(:checked)').first.click()
        page.wait_for_function("typeof window.finishRedraw === 'function'")
        config.best_n = stale
        config.save()
        best.fill("7")
        best.blur()
        latest = page.get_by_role("link", name="Open latest version in a new tab")
        expect(latest).to_be_visible()
        page.evaluate("window.finishRedraw()")
        expect(page.locator("[data-swap-root]")).not_to_have_attribute("aria-busy", "true")
        expect(best).to_have_value("7")
        expect(best).to_be_disabled()
        expect(latest).to_have_attribute("target", "_blank")
