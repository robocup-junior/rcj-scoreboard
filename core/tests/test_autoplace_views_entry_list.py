"""Auto-place entry points: the fixtures page button and one-round runs."""

import datetime
from urllib.parse import quote

import pytest

from core.tests.autoplace_views_helpers import (
    _progress_url,
    _url,
)
from core.tests.autoplace_views_helpers import draft_stage as draft_stage
from core.tests.autoplace_views_helpers import frozen_stage as frozen_stage
from core.tests.autoplace_views_helpers import ready_stage as ready_stage
from core.tests.factories import StageRoundFactory
from soccer.models import STAGE_TYPE_SWISS, Match
from soccer.tests.factories import MatchFactory
from soccer.views.autoplace import build_plan
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


class TestFromTheFixturesPage:
    """The fixtures page's Auto-place button sends the host through this page and back (``next``)."""

    def _page(self, stage):
        return _url(stage, "tournament:entry_list")

    def test_the_button_and_confirm_and_post_go_back_to_the_page_with_a_message(
        self, host_client, ready_stage
    ):
        resp = host_client.post(_url(ready_stage), {"next": "https://evil.example/x"})
        assert resp.url == _progress_url(ready_stage), "an offsite next is ignored"
        with unlogged_writes("test data: match slot"):
            Match.objects.filter(stage=ready_stage).update(scheduled_start=None, field=None)
        page = self._page(ready_stage)
        body = host_client.get(page).content.decode()
        assert f'href="{_url(ready_stage)}?next={quote(page)}"' in body
        confirm = host_client.get(_url(ready_stage), {"next": page})
        assert confirm.context["cancel_url"] == page
        assert f'<input type="hidden" name="next" value="{page}">' in confirm.content.decode()
        resp = host_client.post(_url(ready_stage), {"next": page}, follow=True)
        assert resp.redirect_chain[-1][0] == page
        assert Match.objects.get(stage=ready_stage).scheduled_start is not None
        assert any(
            "Scheduled automatically 1 match." in m.message for m in resp.context["messages"]
        )
        # The report is still there for Progress.
        assert host_client.get(_progress_url(ready_stage)).status_code == 200


class TestOneRound:
    """W-4: the host may place one round of a stage instead of all of it."""

    @pytest.fixture
    def two_rounds(self, ready_stage):
        # Only Swiss rounds are stored (``stage_round``); a Swiss stage plans every round ahead.
        first = Match.objects.get(stage=ready_stage)
        home, away = first.home_team, first.away_team
        round_1 = StageRoundFactory(stage=ready_stage, index=1)
        round_2 = StageRoundFactory(stage=ready_stage, index=2)
        with unlogged_writes("test data: turn the stage into a Swiss one"):
            Match.objects.filter(pk=first.pk).update(stage_round=round_1)
            type(ready_stage).objects.filter(pk=ready_stage.pk).update(stage_type=STAGE_TYPE_SWISS)
        ready_stage.refresh_from_db()
        second = MatchFactory(
            stage=ready_stage,
            sequence=2,
            home_team=home,
            away_team=away,
            stage_round=round_2,
            scheduled_start=None,
            field=None,
            duration=datetime.timedelta(minutes=25),
        )
        return ready_stage, first.pk, second.pk

    def test_the_confirm_page_offers_the_rounds_and_posting_places_the_picked_round(
        self, host_client, two_rounds
    ):
        stage, first, second = two_rounds
        body = host_client.get(_url(stage)).content.decode()
        assert "Round 1 only (1 match)" in body and "Round 2 only (1 match)" in body
        plan = build_plan(stage, 1)
        assert plan.pending_match_count == 1
        assert [p.match_code for p in plan.proposed_placed] == [Match.objects.get(pk=first).code]
        assert build_plan(stage).pending_match_count == 2
        host_client.post(_url(stage) + "?round=1")
        assert Match.objects.get(pk=first).scheduled_start is not None
        assert Match.objects.get(pk=second).scheduled_start is None
        # Without a round, the rest of the stage is placed.
        host_client.post(_url(stage))
        assert Match.objects.get(pk=second).scheduled_start is not None
