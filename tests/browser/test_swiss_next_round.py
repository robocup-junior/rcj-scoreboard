"""Generate next round of a Swiss stage: what the page says while teams are swapped in the preview."""

from django.urls import reverse
from django.utils import timezone
from playwright.sync_api import expect

from core.tests.factories import StageEntryFactory, StageFactory, StageRoundFactory
from soccer.models import Match
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory


def test_the_bye_sentence_follows_a_swap_into_the_bye_row(host_page, smoke):
    # A swap changes the seats in the browser only; Generate may follow without Update preview.
    stage = StageFactory(league=smoke.league, stage_type="swiss")
    SoccerStageConfigFactory(stage=stage, rr_legs=None, swiss_rounds=3)
    first, second, third = (StageEntryFactory(stage=stage).team for _ in range(3))
    round_1 = StageRoundFactory(stage=stage, index=1)
    played = {"stage": stage, "stage_round": round_1, "status": Match.Status.COMPLETED}
    MatchFactory(
        **played,
        home_team=first,
        away_team=second,
        home_goals=1,
        away_goals=0,
        reported_by=smoke.host,
        reported_at=timezone.now(),
    )
    MatchFactory(
        **played, home_team=third, away_team=None, is_bye=True, home_goals=10, away_goals=0
    )
    host_page.goto(
        reverse(
            "tournament:stage_next_round_confirm",
            kwargs={"slug": smoke.tournament.slug, "abbrev": smoke.league.abbrev, "pk": stage.pk},
        )
    )
    sentence = host_page.locator("[data-bye-recipient]")
    bye_chip = host_page.locator('#fixture-preview tr:has([name="seat-bye"]) .seat-chip')
    other_chip = host_page.locator(
        '#fixture-preview tr:not(:has([name="seat-bye"])) .seat-chip'
    ).first
    expect(sentence).to_have_text(bye_chip.inner_text())
    moved = other_chip.inner_text()

    bye_chip.click()
    other_chip.click()

    expect(bye_chip).to_have_text(moved)
    expect(sentence).to_have_text(moved)
