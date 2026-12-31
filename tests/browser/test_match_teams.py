"""The Teams card of the match page: dragging teams into the pick lists, and its red warning."""

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from core.models import StageEntry
from core.tests.factories import TeamFactory
from tests.browser.conftest import assert_no_console_errors, sign_in
from tests.browser.picklist import pick


def _open(host_page, live_server, smoke):
    match = smoke.matches[0]
    for team in (match.home_team, match.away_team):
        StageEntry.objects.get_or_create(stage=smoke.stage, team=team)
    spare = TeamFactory(league=smoke.league, name="Spare Team")
    StageEntry.objects.create(stage=smoke.stage, team=spare)
    path = reverse(
        "soccer:match_edit", kwargs={"slug": smoke.tournament.slug, "number": match.number}
    )
    host_page.goto(live_server.url + path)
    card = host_page.locator("#match-teams")
    card.get_by_text("All teams (").click()
    return match, spare, card


def _picks(card):
    return [
        card.locator(f'input[name="{side}_team"]:checked').get_attribute("value")
        for side in ("home", "away")
    ]


def test_a_team_dragged_from_the_list_onto_away_is_saved(host_page, live_server, smoke):
    match, spare, card = _open(host_page, live_server, smoke)
    card.get_by_role("button", name="Spare Team").drag_to(card.locator('[data-seat="away"]'))
    assert _picks(card) == [str(match.home_team_id), str(spare.pk)]
    expect(card.locator('[data-seat="away"] [data-pl-pop-btn]')).to_have_text("Spare Team")
    expect(card.locator("[aria-live]").last).to_contain_text("Away team set to Spare Team.")
    expect(card.locator("[data-team][aria-current]")).to_have_count(2)
    card.get_by_role("button", name="Change teams").click()
    host_page.get_by_role("button", name="Change anyway").click()
    expect(host_page.get_by_text(f"Teams of {match.code} changed.")).to_be_visible()
    match.refresh_from_db()
    assert match.away_team_id == spare.pk
    assert_no_console_errors(host_page)


@pytest.mark.parametrize("change", ["a drag", "a pick in the list"])
def test_the_red_warning_shows_only_while_a_team_is_changed(host_page, live_server, smoke, change):
    match, _, card = _open(host_page, live_server, smoke)
    warning = card.locator('[role="alert"]')
    expect(warning.locator(".alert-danger")).to_be_hidden()  # nothing red when the page opens
    away = card.locator('[data-seat="away"]')
    if change == "a drag":
        card.get_by_role("button", name="Spare Team").drag_to(away)
    else:
        pick(away, "Spare Team")
    expect(warning).to_contain_text("Changing teams after pairing")
    expect(warning.locator(".alert-danger")).to_be_visible()
    pick(away, value=match.away_team_id)
    expect(warning.locator(".alert-danger")).to_be_hidden()
    assert_no_console_errors(host_page)


def test_without_javascript_the_red_warning_is_on_the_teams_card(browser, live_server, smoke):
    context = browser.new_context(base_url=live_server.url, java_script_enabled=False)
    try:
        sign_in(context, live_server, smoke.host)
        _, _, card = _open(context.new_page(), live_server, smoke)
        expect(card.locator('[role="alert"] .alert-danger')).to_be_visible()
    finally:
        context.close()


@pytest.mark.parametrize("source", ["home handle", "the home team in the list"])
def test_dragging_the_other_seats_team_onto_away_swaps(host_page, live_server, smoke, source):
    match, _, card = _open(host_page, live_server, smoke)
    if source == "home handle":
        dragged = card.locator('[data-seat="home"] [data-seat-handle]')
    else:
        dragged = card.locator(f'[data-team="{match.home_team_id}"]')
    dragged.drag_to(card.locator('[data-seat="away"]'))
    assert _picks(card) == [str(match.away_team_id), str(match.home_team_id)]
    expect(card.get_by_text("Swapped home and away.")).to_be_visible()
    assert_no_console_errors(host_page)
