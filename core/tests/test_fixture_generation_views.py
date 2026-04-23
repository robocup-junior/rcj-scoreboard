"""Tests for StageGenerateFixturesView (#53).

See docs/superpowers/specs/2026-04-24-fixture-generation-ui-design.md.
"""

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
)
from soccer.tests.factories import SoccerStageConfigFactory

pytestmark = pytest.mark.django_db


def _confirm_url(stage):
    return reverse(
        "tournament:stage_generate_fixtures_confirm",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )


def _post_url(stage):
    return reverse(
        "tournament:stage_generate_fixtures",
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


def _rr_stage_with_entries(n=4):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t)
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
    SoccerStageConfigFactory(stage=stage, rr_legs=1)
    for _ in range(n):
        StageEntryFactory(stage=stage)
    return t, stage


class TestGetConfirmPage:
    def test_host_gets_200(self, client):
        t, stage = _rr_stage_with_entries()
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        assert resp.status_code == 200


class TestPermissionMatrix:
    def test_editor_get_403(self, client):
        t, stage = _rr_stage_with_entries()
        client.force_login(_make_editor(t))
        assert client.get(_confirm_url(stage)).status_code == 403

    def test_editor_post_403(self, client):
        t, stage = _rr_stage_with_entries()
        client.force_login(_make_editor(t))
        assert client.post(_post_url(stage)).status_code == 403

    def test_viewer_get_404(self, client):
        # Private tournament; anon/unrelated user can't see it.
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        client.force_login(UserFactory())  # no membership
        assert client.get(_confirm_url(stage)).status_code == 404

    def test_viewer_post_404(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        client.force_login(UserFactory())
        assert client.post(_post_url(stage)).status_code == 404

    def test_anon_get_redirects_to_login(self, client):
        _t, stage = _rr_stage_with_entries()
        resp = client.get(_confirm_url(stage))
        assert resp.status_code == 302
        assert "/accounts/login/" in resp["Location"]

    def test_anon_post_redirects_to_login(self, client):
        _t, stage = _rr_stage_with_entries()
        resp = client.post(_post_url(stage))
        assert resp.status_code == 302
        assert "/accounts/login/" in resp["Location"]

    def test_put_not_allowed(self, client):
        t, stage = _rr_stage_with_entries()
        client.force_login(_make_host(t))
        assert client.put(_post_url(stage)).status_code == 405
