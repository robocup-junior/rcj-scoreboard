"""Checklist notices at the table (#403): the match page and the referee payload show them."""

import pytest
from django.urls import reverse

from soccer.models import InspectionChecklistItem, InspectionPoint
from soccer.tests.factories import LeagueInspectionProfileFactory, MatchFactory
from soccer.tests.referee_api_helpers import mint_scorer_token

pytestmark = pytest.mark.django_db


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

    def match_url(self, match):
        return reverse(
            "soccer:match_edit",
            kwargs={"slug": match.stage.league.tournament.slug, "number": match.number},
        )

    def test_a_checklist_without_notices_shows_none(self, client, scorer_client, match):
        assert self.payload(client, match)["inspection_notices"] == []
        assert (
            'id="inspection-notices"'
            not in scorer_client.get(self.match_url(match)).content.decode()
        )

    def test_notices_reach_the_match_page_and_the_payload(self, client, scorer_client, match):
        checklist = InspectionPoint.objects.get(league=match.stage.league).checklist
        for position, label in enumerate(("Remove the tape", "Bring a spare"), start=100):
            InspectionChecklistItem.objects.create(
                checklist=checklist,
                key=f"notice_{position}",
                label=label,
                kind="notice",
                position=position,
            )
        InspectionChecklistItem.objects.create(
            checklist=checklist,
            key="notice_off",
            label="Switched off",
            kind="notice",
            position=102,
            active=False,
        )
        assert self.payload(client, match)["inspection_notices"] == [
            "Remove the tape",
            "Bring a spare",
        ]
        body = scorer_client.get(self.match_url(match)).content.decode()
        assert 'id="inspection-notices"' in body and "Remove the tape" in body
        assert "Switched off" not in body
