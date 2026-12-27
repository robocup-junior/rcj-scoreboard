"""The pairings preview before fixtures are generated: swapping teams between seats."""

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from core.tests.factories import StageEntryFactory, StageFactory
from soccer.tests.factories import SoccerStageConfigFactory


@pytest.fixture
def preview_rows(host_page, smoke):
    """The rows of a round-robin stage's preview (four teams, so no byes)."""
    stage = StageFactory(league=smoke.league, stage_type="round_robin")
    SoccerStageConfigFactory(stage=stage, rr_legs=1)
    StageEntryFactory.create_batch(4, stage=stage)
    host_page.goto(
        reverse(
            "tournament:stage_generate_fixtures_confirm",
            kwargs={"slug": smoke.tournament.slug, "abbrev": smoke.league.abbrev, "pk": stage.pk},
        )
    )
    return host_page.locator("#fixture-preview tbody tr")


def _values(chips):
    return [
        chips.nth(i).locator("xpath=following-sibling::select[1]").input_value() for i in (0, 1)
    ]


def _expect_shown(chip, side, team):
    """The chip shows ``team``, and its accessible name says so too."""
    expect(chip).to_have_text(team)
    name = chip.get_attribute("aria-label")
    assert name.startswith(f"{side} team of ") and name.endswith(f": {team}"), name
    expect(chip).to_have_accessible_name(name)


def test_the_turn_button_swaps_home_and_away_of_its_row(host_page, preview_rows):
    row = preview_rows.first
    chips = row.locator(".seat-chip")
    home, away = chips.nth(0).inner_text(), chips.nth(1).inner_text()
    before = _values(chips)
    code = row.locator("td").first.inner_text().strip()

    host_page.get_by_role("button", name=f"Swap home and away of {code}", exact=True).click()

    assert _values(chips) == before[::-1]
    _expect_shown(chips.nth(0), "Home", away)
    _expect_shown(chips.nth(1), "Away", home)


def test_dragging_a_team_onto_another_row_swaps_the_two(preview_rows):
    source = preview_rows.nth(0).locator(".seat-chip").nth(0)
    target = preview_rows.nth(1).locator(".seat-chip").nth(1)
    moved, displaced = source.inner_text(), target.inner_text()
    assert moved != displaced

    source.drag_to(target)

    _expect_shown(source, "Home", displaced)
    _expect_shown(target, "Away", moved)
