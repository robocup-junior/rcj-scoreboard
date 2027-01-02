"""The pairings preview before fixtures are generated: swapping teams between seats."""

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from core.tests.factories import StageEntryFactory, StageFactory
from soccer.fixtures import generate_swiss_round
from soccer.models import Match
from soccer.services.match_teams import change_teams
from soccer.tests.factories import SoccerStageConfigFactory
from soccer.tests.swiss_fixtures_helpers import _play


@pytest.fixture
def open_preview(host_page, smoke):
    """Open the preview of a new stage of four teams (so no byes); gives the stage and its rows."""

    def _open(stage_type, **config):
        stage = StageFactory(league=smoke.league, stage_type=stage_type)
        SoccerStageConfigFactory(stage=stage, **config)
        StageEntryFactory.create_batch(4, stage=stage)
        host_page.goto(
            reverse(
                "tournament:stage_generate_fixtures_confirm",
                kwargs={
                    "slug": smoke.tournament.slug,
                    "abbrev": smoke.league.abbrev,
                    "pk": stage.pk,
                },
            )
        )
        return stage, host_page.locator("#fixture-preview tbody tr")

    return _open


def _shown(rows):
    """``[(home, away)]`` as the page shows them, row by row."""
    return [tuple(rows.nth(i).locator(".seat-chip").all_inner_texts()) for i in range(rows.count())]


def _generate(page, stage):
    """Press Generate; ``[(home, away)]`` of the paired matches it saved, in the preview's order."""
    with page.expect_navigation():
        page.locator(".page-actions-primary").click()
    return [
        (m.home_team.name, m.away_team.name)
        for m in Match.objects.filter(stage=stage, is_bye=False, home_team__isnull=False).order_by(
            "sequence"
        )
    ]


def _expect_shown(chip, side, team):
    """The chip shows ``team``, and its accessible name says so too."""
    expect(chip).to_have_text(team)
    name = chip.get_attribute("aria-label")
    assert name.startswith(f"{side} team of ") and name.endswith(f": {team}"), name
    expect(chip).to_have_accessible_name(name)


def test_the_turn_button_swaps_home_and_away_of_its_row(host_page, open_preview):
    stage, rows = open_preview("swiss", rr_legs=None, swiss_rounds=3)
    before = _shown(rows)
    home, away = before[0]
    code = rows.first.locator("td").first.inner_text().strip()

    host_page.get_by_role("button", name=f"Swap home and away of {code}", exact=True).click()

    chips = rows.first.locator(".seat-chip")
    _expect_shown(chips.nth(0), "Home", away)
    _expect_shown(chips.nth(1), "Away", home)
    assert _shown(rows) == [(away, home), *before[1:]]
    assert _generate(host_page, stage) == [(away, home), *before[1:]]


def test_the_set_by_hand_mark_follows_a_turned_pair_and_ends_with_a_swap(host_page, smoke):
    stage = StageFactory(league=smoke.league, stage_type="swiss")
    SoccerStageConfigFactory(stage=stage, rr_legs=None, swiss_rounds=3)
    team = StageEntryFactory.create_batch(4, stage=stage)[0].team
    _play(generate_swiss_round(stage))
    planned = Match.objects.filter(stage=stage, stage_round__index=2).select_related("stage_round")
    change_teams(planned[0], team, None, version=planned[0].version, confirmed=True)  # one seat
    kwargs = {"slug": smoke.tournament.slug, "abbrev": smoke.league.abbrev, "pk": stage.pk}
    host_page.goto(reverse("tournament:stage_next_round_confirm", kwargs=kwargs) + "?hand-set=keep")
    rows = host_page.locator("#fixture-preview tbody tr")
    kept = rows.filter(has=host_page.locator("[data-by-hand]"))
    other = rows.filter(has_not=host_page.locator("[data-by-hand]")).first
    home, away = (kept.locator("td").nth(i).locator("[data-by-hand]") for i in (2, 3))
    expect(home).to_be_visible()
    expect(away).to_be_hidden()

    kept.locator(".seat-turn").click()
    expect(home).to_be_hidden()
    expect(away).to_be_visible()

    kept.locator(".seat-chip").nth(1).drag_to(other.locator(".seat-chip").nth(0))
    expect(kept.locator("[data-by-hand]:visible")).to_have_count(0)


def test_dragging_a_team_onto_another_swaps_the_two_in_every_row(host_page, open_preview):
    # In a round robin a seat is on every row its team plays: the swap shows on all of them,
    # and one pair alone cannot be turned, so there is no turn button.
    stage, rows = open_preview("round_robin", rr_legs=1)
    before = _shown(rows)
    source = rows.nth(0).locator(".seat-chip").nth(0)
    target = rows.nth(1).locator(".seat-chip").nth(1)
    moved, displaced = source.inner_text(), target.inner_text()
    assert moved != displaced

    source.drag_to(target)

    _expect_shown(source, "Home", displaced)
    _expect_shown(target, "Away", moved)
    other = {moved: displaced, displaced: moved}
    after = [tuple(other.get(name, name) for name in pair) for pair in before]
    assert _shown(rows) == after
    expect(host_page.locator("#fixture-preview .seat-turn")).to_have_count(0)
    assert _generate(host_page, stage) == after
