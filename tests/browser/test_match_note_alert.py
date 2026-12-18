"""The dashboard points managers to the review whose kickoff comes first."""

from datetime import timedelta

from django.urls import reverse
from django.utils import timezone
from playwright.sync_api import expect

from core.tests.factories import LeagueFactory
from soccer.tests.factories import MatchFactory, make_soccer_stage, report_match


def test_alert_opens_earliest_review(host_page, live_server, smoke):
    """Use a live dashboard because JS picks the next link across to-do cards."""
    second = LeagueFactory(tournament=smoke.tournament, order=smoke.league.order + 1)
    stage, _ = make_soccer_stage(league=second)
    later, sooner = smoke.matches[0], MatchFactory(stage=stage)
    for match, minutes in [(later, 45), (sooner, 15)]:
        report_match(match, 1, 0, comment="Check the bumper.")
        MatchFactory(
            stage=match.stage,
            home_team=match.home_team,
            scheduled_start=timezone.now() + timedelta(minutes=minutes),
        )

    slug = smoke.tournament.slug
    host_page.goto(live_server.url + reverse("tournament:dashboard", kwargs={"slug": slug}))
    host_page.locator(".toast-item a").click()
    review = reverse("soccer:match_note_review", kwargs={"slug": slug, "number": sooner.number})
    expect(host_page).to_have_url(live_server.url + review)
