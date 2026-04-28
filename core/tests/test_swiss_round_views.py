"""Tests for StageNextRoundView (#54).

See docs/superpowers/specs/2026-04-28-swiss-next-round-ui-design.md.
"""

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    StageRoundFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import STAGE_TYPE_SWISS
from soccer.tests.factories import SoccerStageConfigFactory

pytestmark = pytest.mark.django_db


def _confirm_url(stage):
    return reverse(
        "tournament:stage_next_round_confirm",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )


def _post_url(stage):
    return reverse(
        "tournament:stage_next_round",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )


def _make_host(tournament):
    user = UserFactory()
    TournamentMembershipFactory(
        user=user, tournament=tournament, role=TournamentMembership.Role.HOST
    )
    return user


def _make_editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(
        user=user, tournament=tournament, role=TournamentMembership.Role.EDITOR
    )
    return user


def _swiss_stage(*, public=True, with_round_1=True, n_entries=4):
    """Returns ``(tournament, stage)`` with a Swiss stage that has
    round 1 generated and ready (no scheduled matches outstanding).
    """
    t = TournamentFactory(is_public=public)
    league = LeagueFactory(tournament=t)
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
    for _ in range(n_entries):
        StageEntryFactory(stage=stage)
    if with_round_1:
        StageRoundFactory(stage=stage, index=1)
    return t, stage


class TestPermissionMatrix:
    def test_host_get_returns_200(self, client):
        t, stage = _swiss_stage()
        client.force_login(_make_host(t))
        assert client.get(_confirm_url(stage)).status_code == 200

    def test_editor_get_403(self, client):
        t, stage = _swiss_stage()
        client.force_login(_make_editor(t))
        assert client.get(_confirm_url(stage)).status_code == 403

    def test_editor_post_403(self, client):
        t, stage = _swiss_stage()
        client.force_login(_make_editor(t))
        assert client.post(_post_url(stage)).status_code == 403

    def test_viewer_on_public_tournament_get_403(self, client):
        _t, stage = _swiss_stage(public=True)
        client.force_login(UserFactory())  # no membership
        assert client.get(_confirm_url(stage)).status_code == 403

    def test_viewer_on_private_tournament_get_404(self, client):
        _t, stage = _swiss_stage(public=False)
        client.force_login(UserFactory())  # no membership
        assert client.get(_confirm_url(stage)).status_code == 404

    def test_anon_on_public_redirects_to_login(self, client):
        _t, stage = _swiss_stage(public=True)
        resp = client.get(_confirm_url(stage))
        assert resp.status_code == 302
        assert "/accounts/login/" in resp["Location"]

    def test_anon_on_private_returns_404(self, client):
        _t, stage = _swiss_stage(public=False)
        assert client.get(_confirm_url(stage)).status_code == 404

    def test_post_url_resolves_to_same_view_class(self, client):
        # The form's action= reverses stage_next_round; both URL
        # names must reach the same view, so the GET path on the
        # POST URL also returns 200 for a host.
        t, stage = _swiss_stage()
        client.force_login(_make_host(t))
        assert client.get(_post_url(stage)).status_code == 200


class TestSummaryCard:
    def test_renders_current_and_target_round(self, client):
        t, stage = _swiss_stage(with_round_1=True, n_entries=4)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        body = resp.content.decode()
        assert "Current round" in body
        assert "1 of 3" in body  # current 1, max 3
        assert "Target round" in body
        # Target round 2 appears in the heading-area or summary;
        # assert it appears as a number row.
        assert ">2<" in body or " 2 " in body

    def test_predicted_match_count_even_n(self, client):
        t, stage = _swiss_stage(n_entries=4)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        # 4 active teams -> 2 paired matches, no bye.
        assert "2" in resp.content.decode()
        plan = resp.context["plan"]
        assert plan.predicted_match_count == 2
        assert plan.active_entry_count == 4

    def test_predicted_match_count_odd_n_includes_bye(self, client):
        t, stage = _swiss_stage(n_entries=5)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        # (5 + 1) // 2 = 3 (two paired matches + one bye row).
        assert plan.predicted_match_count == 3
        assert plan.active_entry_count == 5

    def test_no_round_yet_target_is_1(self, client):
        t, stage = _swiss_stage(with_round_1=False, n_entries=4)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert plan.current_round_index == 0
        assert plan.target_round_index == 1
