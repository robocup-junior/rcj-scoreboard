"""The one-time every-game offer for existing profiles, and host notices at the table (#403)."""

import sys
import types
from types import SimpleNamespace

import pytest
from django.urls import reverse
from django.utils import timezone

from soccer.models import LeagueInspectionProfile
from soccer.tests.factories import LeagueInspectionProfileFactory, MatchFactory
from soccer.tests.referee_api_helpers import mint_scorer_token
from soccer.tests.test_inspection_views import league_url

pytestmark = pytest.mark.django_db


def offer_profile(league, **kwargs):
    return LeagueInspectionProfileFactory(
        league=league, category="infrared", every_game_offer_dismissed=False, **kwargs
    )


def page(host_client, league):
    return host_client.get(league_url("soccer:inspection_profile", league)).content.decode()


class TestOffer:
    def test_an_existing_profile_sees_the_note_with_the_count(self, host_client, league, stage):
        offer_profile(league)
        MatchFactory(stage=stage, scheduled_start=timezone.now())
        body = page(host_client, league)
        assert 'id="every-game-offer"' in body
        assert "1 match today needs a pre-game inspection" in body

    def test_not_now_dismisses_it_for_good(self, host_client, league):
        profile = offer_profile(league)
        url = league_url("soccer:inspection_profile", league)
        assert host_client.post(url, {"dismiss_offer": "1"}).status_code == 302
        profile.refresh_from_db()
        assert profile.every_game_offer_dismissed and profile.mode == "daily"
        assert 'id="every-game-offer"' not in page(host_client, league)

    def test_saving_the_profile_settles_the_offer(self, host_client, league):
        profile = offer_profile(league)
        host_client.post(
            league_url("soccer:inspection_profile", league),
            {"category": "infrared", "robots_per_team": 2, "mode": "daily"},
        )
        profile.refresh_from_db()
        assert profile.every_game_offer_dismissed and profile.mode == "daily"

    def test_new_and_every_game_profiles_see_no_offer(self, host_client, league):
        assert 'id="every-game-offer"' not in page(host_client, league)  # no profile yet
        LeagueInspectionProfile.objects.create(league=league, category="infrared")
        body = page(host_client, league)
        assert 'id="every-game-offer"' not in body

    def test_an_every_game_profile_that_was_flagged_sees_no_offer(self, host_client, league):
        offer_profile(league, mode="every_game")
        assert 'id="every-game-offer"' not in page(host_client, league)


class TestNotices:
    @pytest.fixture
    def match(self, stage):
        LeagueInspectionProfileFactory(league=stage.league, mode="daily")
        return MatchFactory(stage=stage)

    def payload(self, client, match):
        _t, raw, _ = mint_scorer_token(match)
        return client.get(
            reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}"
        ).json()

    def test_without_the_custom_items_module_there_are_none(self, client, scorer_client, match):
        assert self.payload(client, match)["inspection_notices"] == []
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": match.stage.league.tournament.slug, "number": match.number},
        )
        assert 'id="inspection-notices"' not in scorer_client.get(url).content.decode()

    def test_notices_reach_the_match_page_and_the_payload(
        self, client, scorer_client, match, monkeypatch
    ):
        fake = types.ModuleType("soccer.inspection_custom")
        fake.checklist_for = lambda league, category: (
            (),
            [SimpleNamespace(label="Remove the tape"), SimpleNamespace(label="Bring a spare")],
        )
        monkeypatch.setitem(sys.modules, "soccer.inspection_custom", fake)
        assert self.payload(client, match)["inspection_notices"] == [
            "Remove the tape",
            "Bring a spare",
        ]
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": match.stage.league.tournament.slug, "number": match.number},
        )
        body = scorer_client.get(url).content.decode()
        assert 'id="inspection-notices"' in body and "Remove the tape" in body
