"""The Teams card of the match page: dragging teams into the pick lists."""

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from core.models import StageEntry
from core.tests.factories import TeamFactory
from tests.browser.conftest import assert_no_console_errors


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
    confirm = host_page.get_by_role("button", name="Change anyway")
    done = host_page.get_by_text(f"Teams of {match.code} changed.")
    expect(confirm.or_(done)).to_be_visible()
    if confirm.is_visible():
        confirm.click()
    expect(done).to_be_visible()
    match.refresh_from_db()
    assert match.away_team_id == spare.pk
    assert_no_console_errors(host_page)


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
